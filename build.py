#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a card from a profile.

    ./build.py --profile NAME --base CARD --out OUT.img [--work DIR] [--osm PBF] [--area NAME,...]
               [--addr-area NAME] [--addresses CSV] [--local FILE] [--what TEXT] [--prev IMG] [--stage DIR]
               [--join PROFILE:PBF[:CSV]] [--write GROUPS] [--map-from CARD | --restamp-from CARD] [--only STEP | --from STEP] [--list] [--no-doctor]
               [--replace]
    ./build.py init [--card IMAGE] [--country CODE] [--yes] [--no-doctor] [...]
    ./build.py doctor [--profile NAME] [--base CARD] [--out OUT.img] [--work DIR] [--osm PBF] [--area NAME,...]
              [--local FILE] [--unit NAME[,NAME]] [--max-age DAYS]
    ./build.py --profile NAME --units ZE1,ZE0,ME0 --out OUT-{unit}-SLUG.img [--base CARD] [--work DIR] [...]
    ./build.py --recipe FILE --out OUT.img [--work DIR] [--base CARD] [--store DIR] [--only STEP | --from STEP] [--list]
               [--replace]
    ./build.py --recipe FILE --only country.NAME [--store DIR] [--base CARD]

`init` asks about a card image and a country, downloads the extract, and writes a profile and a local
file under local/ for a country update (see tools/wizard.py, or `build.py init --help`).

`doctor` checks the setup before a build and runs nothing: tools, disk space, the base card, the OSM
extract and the optional inputs, one OK, WARN or FAIL line each (see tools/doctor.py). A build runs its
quick checks (tools, base card, its CWS_SYS when a cws_url is set, a named extract) first and stops on a
FAIL; --no-doctor skips them.

Everything specific to a region, a unit or a data source is in profiles/NAME.toml. [build] mode
picks the chain:

  generate  A card from scratch on the unit's base card: background, roads, coarse file,
            building-scale map, addresses and POI icons for the profile's areas
            (build_gen_lev.py, poi_apply.py, build_poicap.py). OUT is
            CARDS/builds/<prefix>-<number>-<unit>-<slug>.img; the unit and slug are read from
            that name, and CARDS is the directory two levels up.
  area      The base card keeps its own map. Its roads are stripped and one area's roads are
            rebuilt from OSM. With an [addr] table, the country's street search is rewritten
            from the addresses inside the area (build_addr_country.py), each placed in the
            settlement the card's factory street file points to, or under one municipality
            when the area names one. --addr-area takes the addresses of a smaller area than
            the roads, for a card with a whole country's roads and one town's street search;
            --addresses overrides the register CSV at [data] addresses. An area with
            addr = false keeps the card's. With [build] inter, the country's intersection
            search is written from the rebuilt roads (build_inter.py),
            and with [build] point its POI search from OSM (build_point.py). Every other
            address file stays the card's. --base is the card image, only read.
            With cws_url (or cws_apn) set in the profile or its local file, the cws step
            writes the CARWINGS server into the card, as in generate mode.
            The factory step clears the work dir's copies of an earlier base; later steps
            refuse to run on them.
            --join PROFILE:PBF[:CSV] builds a second country onto the same card (more, with
            commas): each country's roads are cut at its border and joined, the cells of
            all are rebuilt under the first profile's settings, and each country gets its
            own search files (steps NAME.addr, NAME.inter, ...).
            A country that shares the rebuilt cells and is not built keeps a hole there,
            and the neighbours step takes its search files off the card.

--recipe FILE builds a card of several countries in area mode through a store kept between
builds (tools/store_build.py). FILE is TOML: base and store at the top, then a [[country]] table
for each country with profile and osm, and area, addresses and local where needed. Each country
is built once into STORE/countries/<iso>/ (steps country.NAME): its roads cut at its border, its
own level-5 pick, its background shapes cut at its relation, its facility lists. Each cell is
built once into STORE/cells/<cell>/ (steps cell.CELL) from the stock tile and the products of the
countries in it. The rest are the card's steps, in the work folder: the coarse file from every
cell, which writes its graph words into the work folder's copies of the tiles, each country's
search files, and the card. Every step keeps a stamp of its inputs, so a run again skips what is
done and goes on where the last one stopped; a country added or changed redoes its own product,
its cells and the card. The cells run side by side, each in a build.py of its own, as many at once
as [build] jobs (or the recipe's jobs) allows. The first country's settings apply in every cell,
as with --join. --only country.NAME builds that country's product and reads nothing of the
others: no --out, no other extract, and no base card unless the profile leaves its cells to it.

The card is written as OUT.partial (in generate mode with its manifest as MANIFEST.partial),
and renamed, with the cards log row, only once the check step passes. A run that starts the card again
removes a .partial left by an earlier run and says so; a finished OUT is never overwritten. In area
mode and for a recipe, --replace gives up a finished OUT: the new card takes its name once it has
passed the check. A generate card takes the next number.

--units builds one card per unit with one command (Iceland). The first unit is built in full, from
--base or its [units.NAME] base in the local file; each later unit is restamped from that card
(--restamp-from) on its own [units.NAME] base. OUT holds {unit}, or the unit's name in the file name
(IS-139-ZE1-x.img) is replaced, so each card keeps the number and the slug. --work is then the parent
of one work dir per card (default build/<name of each OUT>). Each card runs as its own build.py, checks
included, and the run stops at the first one that fails; rerun with the finished units dropped from the list.
With --restamp-from CARD, every unit of the list is restamped from that finished card, so an earlier
build goes onto more units without being built again (--units ZE0,ME0 --restamp-from IS-152-ZE1-x.img).
--map-from, --from, --only, --stage, --prev and --list belong to one card and are refused.

--addresses and --addr-area are read in area mode only; --what, --prev, --stage, --write, --map-from
and --restamp-from in generate mode only. A flag the profile's mode does not read stops the build.

The coarse file, levels 3 and 4, is drawn near the factory card's: no small lakes, no canals on
level 3, and no woods in Finland, Norway and Sweden. [build] coarse_detail = "full" draws everything
OSM has there; "light" is the default. Both act only with [build] background. Changing it in a work
folder takes a run from the background step. A card of several countries has the first one's.

--work holds everything generated (default build/<name of OUT>). The profile's `local` file, or
--local, is merged over the profile table by table; it holds paths and values that belong to one
machine. Each step prints the command it runs, so a step can be repeated by hand. --list names
the steps, --only runs one and --from resumes at one.
"""
import glob, hashlib, json, os, re, shlex, shutil, subprocess, sys
from typing import Any, TypedDict

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, 'tools')
sys.path.insert(0, TOOLS)
import buildstamp
import cardcopy
import cws_sys
import clarion_profile

GENERATE_STEPS = ['prep', 'cards', 'poi', 'icons', 'addr', 'background', 'consent', 'cws', 'label', 'check']
AREA_STEPS = ['factory', 'osm', 'strip', 'roads', 'coarse', 'sec4', 'background', 'cameras', 'icons', 'icode', 'addr', 'inter', 'point', 'ev', 'frway', 'zcode', 'house', 'master',
              'card', 'neighbours', 'font', 'cws', 'check']


def run(*args, env=None):
    cmd = [str(a) for a in args]
    if cmd[0].endswith('.py'): cmd.insert(0, sys.executable)
    shown = ['python3' if c == sys.executable else os.path.relpath(c, HERE) if c.startswith(HERE) else c
             for c in cmd]
    print('\n$', ' '.join(shown), flush=True)
    subprocess.run(cmd, check=True, env=env)


def keep_or_write(path, data):
    """Write data to path through a .tmp, so a run that dies mid-write leaves no short file
    to reuse. A file that holds it already is only touched: on an SMB share the replace is
    refused (EBUSY) while anything still has the old file open."""
    if os.path.exists(path):
        with open(path, 'rb') as f:
            if f.read() == data:
                os.utime(path)
                return
    with open(path + '.tmp', 'wb') as f:
        f.write(data)
    os.replace(path + '.tmp', path)


def scope_limits(raw):
    """addr_scope_check.py's limits from [addr] scope_row_share, scope_big and scope_lost_rows, where the
    profile sets them: a source that knows fewer streets than the card's leaves more of its scopes empty."""
    addr = raw.get('addr', {})
    return [v for key, flag in (('scope_row_share', '--row-share'), ('scope_big', '--big-scope'), ('scope_lost_rows', '--lost-rows'))
            if addr.get(key) is not None for v in (flag, str(addr[key]))]


def run_many(cmds, jobs, gb=None, env=None):
    """Run commands side by side, each one's output printed whole and in the order given; one
    that fails stops the build once all have ended. At most `jobs` at once; with gb, the GB
    each is expected to take, as many as fit the memory free at the start (always one)."""
    import threading
    def one(args):
        cmd = [str(a) for a in args]
        if cmd[0].endswith('.py'): cmd.insert(0, sys.executable)
        shown = ['python3' if c == sys.executable else os.path.relpath(c, HERE) if c.startswith(HERE) else c for c in cmd]
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                           encoding=env.get('PYTHONIOENCODING') if env else None)
        return '\n$ ' + ' '.join(shown) + '\n' + r.stdout, r.returncode, cmd
    need = list(gb) if gb else [0] * len(cmds)
    room = free_gb() if gb else None
    done: dict[int, tuple[str, int, list[str]]] = {}
    lock = threading.Condition()
    busy = {}       # index -> GB
    def work(i):
        try:
            res = one(cmds[i])
        except Exception as e:       # a program that cannot be started: a failure like any other, not a hang
            res = ('\n$ ' + ' '.join(str(a) for a in cmds[i]) + '\n%s: %s\n' % (type(e).__name__, e), 127,
                   [str(a) for a in cmds[i]])
        finally:
            with lock:
                del busy[i]; lock.notify_all()
        with lock:
            done[i] = res
    threads = []
    for i in sorted(range(len(cmds)), key=lambda i: -need[i]):      # the largest first, the small ones beside it
        with lock:
            while busy and (len(busy) >= max(1, jobs) or room is not None and sum(busy.values()) + need[i] > room):
                lock.wait()
            busy[i] = need[i]
        t = threading.Thread(target=work, args=(i,)); t.start(); threads.append(t)
    for t in threads: t.join()
    for i in range(len(cmds)): print(done[i][0], end='', flush=True)
    for i in range(len(cmds)):
        if done[i][1]: raise subprocess.CalledProcessError(done[i][1], done[i][2])


def free_gb():
    """The memory free for new processes, in GB, or None where the system does not say."""
    try:
        with open('/proc/meminfo') as f:
            return next(int(l.split()[1]) for l in f if l.startswith('MemAvailable:')) / 1e6
    except (OSError, StopIteration):
        pass
    if sys.platform == 'darwin':
        try:
            out = subprocess.run(['vm_stat'], capture_output=True, text=True, check=True).stdout
            size = int(re.search(r'page size of (\d+)', out).group(1))      # type: ignore[union-attr]
            pages = sum(int(m.group(1)) for k in ('free', 'inactive', 'speculative', 'purgeable')
                        if (m := re.search(r'Pages %s:\s+(\d+)' % k, out)))
            return pages * size / 1e9
        except (OSError, subprocess.CalledProcessError, AttributeError):
            return None
    return None


def jobs_for(B, n, gb=None):
    """How many of n processes of about `gb` GB each to run at once: [build] jobs, else what the
    cores and the free memory allow. Without gb the caller weighs the memory itself (run_many's
    gb). Where the system does not say its free memory (macOS), one."""
    if B.get('jobs') is not None: return max(1, int(B['jobs']))
    free = free_gb()
    if free is None: return 1
    return max(1, min(n, os.cpu_count() or 1, *([int(free // gb)] if gb else [])))


def tool(name):
    return os.path.join(TOOLS, name)


def pins():
    """{library: version} pinned in pyproject.toml."""
    import tomllib
    with open(os.path.join(HERE, 'pyproject.toml'), 'rb') as f:
        deps = tomllib.load(f)['project']['dependencies']
    return dict(d.split('==') for d in deps if '==' in d)


def need_deps():
    """The steps run under this interpreter, so it must have the pinned library versions."""
    import doctor
    off = doctor.dep_problems(pins())
    if off:
        raise SystemExit('this interpreter has %s; run this as `uv run build.py ...`, which installs '
                         'the versions in uv.lock' % ', '.join(off))


def expand(path):
    return os.path.expanduser(path)


def merge(a, b):
    """b over a, tables merged and everything else replaced."""
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def card_files(base, dest):
    """Copy MAPAL001/*.DAT and MMAIN001.DAT off a card image, or a mounted card, into dest."""
    os.makedirs(dest, exist_ok=True)
    if os.path.isdir(base):
        mapal = os.path.join(base, 'MAPAL001')
        for n in os.listdir(mapal):
            if n.endswith('.DAT'): shutil.copyfile(os.path.join(mapal, n), os.path.join(dest, n))
        shutil.copyfile(os.path.join(base, 'MMAIN001.DAT'), os.path.join(dest, 'MMAIN001.DAT'))
        return
    import fatread
    with fatread.Fat32(base) as fs:
        for path, size, cluster, _ in fs.walk():
            if size and (path == '/MMAIN001.DAT' or (path.startswith('/MAPAL001/') and path.endswith('.DAT'))):
                with open(os.path.join(dest, path.split('/')[-1]), 'wb') as f:
                    f.write(fs.f.read_clusters(cluster, size))


def card_tiles(base):
    """Names of the tiles in the card's MAPAL001 folder, the only record of which cells it ships."""
    if os.path.isdir(base):
        names = os.listdir(os.path.join(base, 'MAPAL001'))
    else:
        import fatread
        with fatread.Fat32(base) as fs:
            names = [p.split('/')[-1] for p, size, _, _ in fs.walk() if size and p.startswith('/MAPAL001/')]
    return [n[:-4] for n in names if re.fullmatch(r'B[0-9A-F]{2}R[0-9A-F]{3}R\.DAT', n)]


def profile_with_cells(P, prof, base, work):
    """The profile path to hand the tools: the profile itself, or a copy with the cells the
    base card and the profile's boxes give when it lists none."""
    if P.cells:
        return P, prof
    if not P.boxes:
        raise SystemExit('profile %s lists no cells and no bbox' % P.name)
    cells = clarion_profile.cells_for(P.boxes, card_tiles(base))
    if not cells:
        raise SystemExit('no tile on %s lies in the bbox of profile %s' % (base, P.name))
    print('cells from the card and the bbox:', ' '.join(cells))
    with open(P.path, encoding='utf-8') as f:
        text = f.read()
    text, n = re.subn(r'^\[grid\]\n', '[grid]\ncells = [%s]\n' % ', '.join('"%s"' % c for c in cells),
                      text, count=1, flags=re.M)
    if not n:
        raise SystemExit('profile %s has no [grid] table' % P.name)
    if 'root' not in P.raw:     # the copy lies in the work dir; its relative paths stay the profile's
        text = 'root = %s\n' % json.dumps(os.path.normpath(P.root)) + text
    path = os.path.join(work, 'profiles', os.path.basename(P.path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    return clarion_profile.load(path), path


def area_cws(P, args):
    """(cws_url, cws_apn) for an area build: the profile's, or its local file's, which wins."""
    raw = merge(P.raw, load_local(P, args.get('local')))
    return raw.get('cws_url'), raw.get('cws_apn')


def tree_refusal(B, addr_conf, addr_area):
    """Why an [addr.tree] build cannot go on, or None. Every file of the card that names rows
    of the area tree must be written anew with it: one the card keeps would name rows by the
    factory tree, which now are other places."""
    if addr_conf.get('municipality'):
        return '[addr.tree] needs the whole country\'s addresses: --addr-area %s is one municipality' % addr_area
    off = [k for k in ('inter', 'point', 'ev', 'frway') if not B.get(k)]
    if off:
        return ('[addr.tree] rewrites the area tree, so the card\'s %s files would name the wrong rows: set [build] %s'
                % (', '.join(off), ', '.join(k + ' = true' for k in off)))
    return None


def background_extract(osm, areas_file, relations, B):
    """bg.pickle, the shapes and boundary of the relations from OSM (bg_osm.py extract)."""
    extract = ['extract', osm, areas_file, '--relation', ','.join(map(str, relations)),
               *(['--admin', B['background_admin']] if B.get('background_admin') else []),
               *(['--border'] if B.get('background_border') else []),
               *(['--seats', ','.join(B['background_seats'])] if B.get('background_seats') else [])]
    # the shapes read from the extract are the same until the extract, what is asked of it or
    # the tool changes: a resumed or repeated build reads them once
    st = os.stat(osm)
    with open(tool('bg_osm.py'), 'rb') as f:
        stamp = json.dumps([extract, st.st_size, st.st_mtime_ns, hashlib.sha1(f.read()).hexdigest()])
    stamp_file = areas_file + '.stamp'
    had = None
    if os.path.exists(areas_file) and os.path.exists(stamp_file):
        with open(stamp_file) as f: had = f.read()
    if had == stamp:
        print('the background shapes of this extract are in %s already' % areas_file)
    else:
        if os.path.exists(stamp_file): os.remove(stamp_file)
        run(tool('bg_osm.py'), *extract)
        with open(stamp_file, 'w') as f: f.write(stamp)
    return areas_file


# ISO numeric codes of the countries light draws no coarse woods in. The factory card has practically
# none in Finland and Norway (0.0 % of the ground). Sweden is a choice: the card paints about 3 %
# there, some of it near Norway. A country not listed keeps its woods.
NO_WOODS = (246, 578, 752)


def coarse_detail(B):
    """What the coarse file is drawn with: [build] coarse_detail, "light" when not set. Without
    [build] background nothing is drawn, so only a written "light" is refused."""
    detail = B.get('coarse_detail')
    if detail is None:
        return 'light' if B.get('background') else 'full'
    if detail not in ('full', 'light'):
        raise SystemExit('[build] coarse_detail is "full" or "light", not %s' % as_toml(detail))
    if detail == 'light' and not B.get('background'):
        raise SystemExit('[build] coarse_detail = "light" needs [build] background; without it the card keeps its own coarse file')
    return detail


def detail_args(detail, countries):
    """The bg_osm.py arguments for a coarse_detail. countries: (iso, outline file or None) each."""
    if detail != 'light':
        return []
    bare = [(iso, path) for iso, path in countries if iso in NO_WOODS]
    if bare and len(bare) == len(countries):
        woods = ['--no-woods', 'all']
    elif all(path for _, path in bare):
        woods = [a for _, path in bare for a in ('--no-woods', path)]
    else:
        print('the woods stay: --join does not know where each of its countries ends (a --recipe does)')
        woods = []
    return ['--coarse-detail', 'light', *woods]


def drawn_detail(work):
    """The coarse_detail the work folder's coarse file was last drawn with."""
    path = os.path.join(work, 'coarse-detail')
    if not os.path.exists(path):
        return 'full'
    with open(path) as f:
        return f.read().strip()


def note_detail(work, detail):
    with open(os.path.join(work, 'coarse-detail'), 'w') as f:
        f.write(detail + '\n')


def check_detail(work, detail, plan, args):
    """Stop a run that skips the background step while the folder's coarse file has the other detail."""
    names = [n for n, _ in plan]
    start = args.get('only') or args.get('from')
    if (start in names and 'background' in names and names.index(start) > names.index('background')
            and drawn_detail(work) != detail):
        raise SystemExit('%s: the coarse file there was drawn with coarse_detail "%s" (before this setting, "full") '
                         'and this build has "%s": run from the background step, or set [build] coarse_detail to match'
                         % (work, drawn_detail(work), detail))


def background_apply(prof, areas_file, B, pairs, detail=()):
    """bg_osm.py apply on (source, result) file pairs, with the profile's background options.
    detail: detail_args, for the coarse file."""
    run(tool('bg_osm.py'), 'apply', '--profile', prof, areas_file, '--themes', B['background'],
        *(['--level6'] if B.get('background_level6') else []),
        *(['--border'] if B.get('background_border') else []),       # the card's country border along OSM's
        *(['--bays', B['background_bays']] if B.get('background_bays') else []),
        *detail,
        '--jobs', jobs_for(B, os.cpu_count() or 1, 1.5),    # forked, so the shapes are shared: about 0.2 GB each on Finland
        *[f for pair in pairs for f in pair])


def label_card(part, out):
    """[build] version_label: the build's label in the map file headers; run after the background."""
    import version_label
    label = version_label.label_for(out)
    print('version label %r written to %d map file headers' % (label, version_label.write_card(part, label)))
    if version_label.dll_state(part) not in ('patched', 'no lz4'):
        print('warning: this base card lacks the getMapVersion patch (navgeneral_patch.py), so the screen shows the year range')
    return label


def label_name(B, out):
    """Stop before any step runs when [build] version_label is set and OUT gives no label."""
    if B.get('version_label'):
        import version_label
        version_label.label_for(out)


def area_steps(P, prof, base, out, work, area, osm, addresses=None, addr_area=None, cws=(None, None), local=None,
               partners=(), host=None, recipe=None, replace=False):
    """The steps for a profile in area mode: factory tiles stay, one area's roads are rebuilt.
    partners: (profile, its path, extract, addresses, local) of each country joined onto the
    card (--join). The map steps then run over every country's cells from their joined roads,
    under this profile's settings; each country's search files are its own steps.
    host: the work folder of the build this one is a partner of; it reads that one's tiles.
    recipe: (store folder, [area of each country]) for build.py --recipe: each country is built
    once into the store, each cell from the countries in it, and only the card steps run here
    (store_build.py)."""
    areas = P.areas
    if area is None and len(areas) == 1: area = next(iter(areas))
    if area not in areas:
        raise SystemExit('pass --area NAME, one of: %s' % (', '.join(areas) or 'none, the profile defines no areas'))
    A = areas[area]
    own_cells = A.setdefault('cells', list(P.cells))     # an area that lists none has the grid's
    if not own_cells:
        raise SystemExit('area %s lists no cells' % area)
    others = []     # (profile, its one area, extract, its search steps)
    for Q, qprof, qosm, qaddr, qlocal in partners:
        if len(Q.areas) != 1:
            raise SystemExit('--join %s: a joined profile has one area' % Q.name)
        if Q.fmt is not P.fmt:
            raise SystemExit('--join %s: built for %s cards, %s for %s' % (Q.name, Q.fmt.name, P.name, P.fmt.name))
        if 'tree' in Q.raw.get('addr', {}) or 'tree' in P.raw.get('addr', {}):
            raise SystemExit('--join: an [addr.tree] rewrites the one area tree file; not joined yet')
        sub = dict(area_steps(Q, qprof, base, out, os.path.join(work, Q.name), None, qosm, qaddr, local=qlocal, host=work,
                              recipe=recipe and (recipe[0], [None])))
        others.append((Q, next(iter(Q.areas.values())), qosm, sub))
    cells = list(dict.fromkeys(own_cells + [c for _, QA, _, _ in others for c in QA['cells']]))
    relations = A['relations'] + [r for _, QA, _, _ in others for r in QA['relations']]
    B = merge(P.raw, local or {}).get('build', {})    # the local file's [build] wins
    detail = coarse_detail(B)
    label_name(B, out)
    j = lambda *a: os.path.join(work, *a)
    js = lambda *a: os.path.join(host or work, *a)     # what a partner reads of its host
    outmap = js('MAPAL001')
    fac = js('factory')
    levs = j('LEV3456R.stripped.DAT')
    tile_src = {c: j(c + '.stripped.DAT') for c in cells}
    tile_roads = {c: j(c + '.roads.DAT') for c in cells}
    roads, turns_all, turns = js('roads.json'), j('turns_all.json'), j('turns.json')
    lev_out = os.path.join(outmap, 'LEV3456R.DAT')
    # what the coarse and sec4 steps wrote, before the background step: it starts from these each time
    lev_roads = j('LEV3456R.roads.DAT')
    tile_sec4 = {c: j(c + '.sec4.DAT') for c in cells}
    # the background step's tiles, which the cameras step reads and never changes
    bg_dir = j('bg')
    tile_bg = {c: os.path.join(bg_dir, c + '.DAT') for c in cells}
    # and the cameras step's, which the icons step reads to make the finished tiles
    cam_tiles = j('cam')
    tile_cam = {c: os.path.join(cam_tiles, c + '.DAT') for c in cells}
    mmain = j('MMAIN001.DAT')
    shapes = {c: js(c + '.shapes.json') for c in cells}
    if recipe:
        shapes = {c: os.path.join(recipe[0], 'cells', c, c + '.shapes.json') for c in cells}

    def product(name):
        """A file of this country's product in the store (--recipe)."""
        assert recipe
        return os.path.join(recipe[0], 'countries', str(P.country), name)
    signs = {c: j(c + '.signs.json') for c in cells}
    addr_dir, inter_dir, point_dir, ev_dir, frway_dir, zcode_dir, house_dir = (
        j('addr'), j('inter'), j('point'), j('ev'), j('frway'), j('zcode'), j('house'))
    addr_area = addr_area or area
    if addr_area not in areas:
        raise SystemExit('--addr-area %s: the profile has no such area' % addr_area)
    addr_cells = [c for c in areas[addr_area]['cells'] if c in cells]
    if len(addr_cells) != len(areas[addr_area]['cells']):
        raise SystemExit('--addr-area %s has cells outside the roads of area %s' % (addr_area, area))
    has_addr = 'addr' in P.raw and areas[addr_area].get('addr', True)
    icode_dir = j('icode')
    want_icode = bool(has_addr and P.raw['addr'].get('tree'))       # [addr.tree]: the area tree written anew from OSM
    icode_arg = ['--icode', icode_dir] if want_icode else []
    # with such a tree the later steps take a point's row from the addresses around it
    streets_arg = ['--streets', os.path.join(j('addr'), 'street_ladders.json')] if want_icode else []
    # Local address builds deliberately leave the rest of the country without street rows.
    country_addr = (addr_area == area and not areas[addr_area].get('municipality')
                    and (P.name not in areas or addr_area == P.name))
    if want_icode and tree_refusal(B, areas[addr_area], addr_area):
        raise SystemExit(tree_refusal(B, areas[addr_area], addr_area))

    def need_osm():
        path = osm or P.osm
        if not path or not os.path.exists(path):
            raise SystemExit('no OSM extract: pass --osm FILE.osm.pbf')
        return path

    base_id = js('factory', '.base')

    def base_key():
        st = os.stat(base)
        return '%s %d %d' % (base, st.st_size, st.st_mtime_ns)

    def same_base():
        """Steps after factory read its copies, which must be of this --base."""
        try:
            with open(base_id) as f:
                ok = f.read() == base_key()
        except OSError:
            ok = False
        if not ok:
            raise SystemExit('%s holds no copy of %s; run from the factory step' % (fac, base))

    def factory():
        # files of an earlier base must not reach this card
        for d in (fac, outmap):
            if os.path.isdir(d):
                shutil.rmtree(d)
        os.makedirs(outmap)
        card_files(base, fac)
        with open(base_id, 'w') as f:
            f.write(base_key())

    def joined_osm():
        """One extract with every joined country, for what is read across their borders."""
        if not others:
            return need_osm()
        path, srcs = j('joined.osm.pbf'), [need_osm()] + [q for _, _, q, _ in others]
        if not os.path.exists(path) or any(os.path.getmtime(q) > os.path.getmtime(path) for q in srcs):
            # extracts of two dates hold two versions of what changed between them: the newer stays
            every, tmp = path + '.all.osh.pbf', path + '.tmp.osm.pbf'
            run('osmium', 'merge', *srcs, '-o', every, '--overwrite')
            run('osmium', 'time-filter', every, '-o', tmp, '--overwrite')
            os.remove(every)
            os.replace(tmp, path)
        return path

    def osm_join():
        """Each country's roads cut at its border and named with it, then joined: a cell two
        of them share is built from both."""
        sets, tsets = [], []
        all_drv = ['--all-drivable'] if (B.get('all_drivable') or os.environ.get('OSM2CLARION_ALL_DRIVABLE') == '1') else []
        profiles = [prof] + [p[1] for p in partners]
        for (Q, QA, pbf), qprof in zip([(P, A, need_osm())] + [o[:3] for o in others], profiles):
            r, ta, t = j('roads.%s.json' % Q.name), j('turns_all.%s.json' % Q.name), j('turns.%s.json' % Q.name)
            run(tool('osm_turns.py'), pbf, ta)
            run(tool('osm_roads.py'), pbf, r, '--public', '--relations', ','.join(map(str, QA['relations'])),
                '--turns', ta, t, '--ramp-names', '--country', str(Q.country), '--cut-at-border', '--ferry-water',
                '--profile', qprof, *all_drv)
            sets.append(r); tsets.append(t)
        run(tool('roads_join.py'), '--cells', ','.join(cells), roads, *sets)
        run(tool('roads_join.py'), '--turns', turns, *tsets)

    def osm_step():
        if others:
            return osm_join()
        pbf = need_osm()
        run(tool('osm_turns.py'), pbf, turns_all)
        all_drv = ['--all-drivable'] if (B.get('all_drivable') or os.environ.get('OSM2CLARION_ALL_DRIVABLE') == '1') else []
        ref_arg = ['--ref-country', '620'] if P.country == 620 else []
        run(tool('osm_roads.py'), pbf, roads, '--public', '--relations', ','.join(map(str, A['relations'])),
            *ref_arg, '--turns', turns_all, turns, '--ramp-names', '--profile', prof, *all_drv)

    def strip():
        same_base()
        pairs = []
        for n in sorted(os.listdir(fac)):
            if not n.endswith('.DAT') or n == 'MMAIN001.DAT': continue
            if n == 'LEV3456R.DAT':
                pairs += [os.path.join(fac, n), levs]
            elif n[:-4] in tile_src:
                pairs += [os.path.join(fac, n), tile_src[n[:-4]]]
            else:     # outside the area the card keeps its map, byte for byte
                shutil.copyfile(os.path.join(fac, n), os.path.join(outmap, n))
        run(tool('road_strip.py'), '--profile', prof, '--cells', ','.join(cells), *pairs)

    def osm_names():
        return 'names' in (B.get('background') or '').split(',')

    def names_dropped(step, done=None):
        """Whether the roads or coarse step left the card's labels inside the area out (it does
        with background names from OSM); done= records it. The background step checks it, so a
        build resumed after the setting changed does not leave the area with no names, or both."""
        path = j('names-dropped.json')
        got = json.load(open(path)) if os.path.exists(path) else {}
        if done is None:
            return got.get(step)
        got[step] = done
        with open(path, 'w') as f:
            json.dump(got, f)

    def bg_boundary():
        """The area boundary of the bg_osm extract on its own (WKB, a few MB), for the roads and
        coarse steps' --drop-names: each of their processes reads it, not the whole bg.pickle."""
        import pickle
        src, out = bg_extract(), j('bg-inside.wkb')
        if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(src):
            with open(src, 'rb') as f:
                inside = pickle.load(f)['inside']
            keep_or_write(out, inside)
        return out

    def roads_step():
        args = ['--keep-names'] * bool(B.get('keep_names')) + ['--upper-names'] * bool(B.get('upper_names'))
        # the card's own labels inside the area give way to OSM's (background step), as on levels 3 to 5
        drop = ['--drop-names', bg_boundary()] if osm_names() else []
        if B.get('turn_restrictions'): args += ['--turn-restrictions', turns]
        if B.get('coarse_graph'): args += ['--coarse-words']   # the coarse step fills them
        # one roads.json for all cells, so the edge nodes of neighbours meet. What needs every
        # way of it is worked out once; each cell then reads its own ways, the cells side by side
        run(tool('rd_build.py'), '--profile', prof, *args, '--split', work, ','.join(cells), roads)
        near = {c: j(c + '.ways.json') for c in cells}
        run_many([(tool('rd_build.py'), '--profile', prof, *args, *drop,
                   *(['--shape-index', shapes[cell]] if has_addr or B.get('frway') else []),     # the frway step reads them too
                   *(['--signposts', signs[cell]] if B.get('signposts') else []),
                   tile_src[cell], tile_roads[cell], cell, near[cell]) for cell in cells],
                 jobs_for(B, len(cells), 6))     # a dense cell (eastern Poland, 760,000 ways) peaks at 5.9 GB
        for c in cells: os.remove(near[c])
        names_dropped('roads', bool(drop))

    def coarse():
        # With the graph on, this also writes hierarchy flags into the roads tile.
        graph = [x for c in cells for x in ('--l2-tile', tile_roads[c])] if B.get('coarse_graph') else []
        # the seams are sealed towards the cells the strip step cut, which are the area's
        # with background names from OSM, the card's own labels inside the area go here, before the
        # route labels are numbered (a road shape points at its label by word offset)
        drop = ['--drop-names', bg_boundary()] if osm_names() else []
        run(tool('lev_add_roads.py'), '--profile', prof, '--cells', ','.join(cells), *graph, *drop, levs, lev_roads, roads)
        shutil.copyfile(lev_roads, lev_out)
        names_dropped('coarse', bool(drop))

    def sec4():
        for cell in cells:
            dest = tile_sec4[cell]
            if B.get('sec4'):
                run(tool('sec4_write.py'), tile_roads[cell], dest, '--country', P.country, *['--parcel-countries'] * bool(others),
                    *(['--signposts', signs[cell]] if B.get('signposts') else []))
                if B.get('signposts'): run(tool('sec4_check.py'), dest, '--sidecar', signs[cell])
            else:
                shutil.copyfile(tile_roads[cell], dest)
            shutil.copyfile(dest, os.path.join(outmap, cell + '.DAT'))

    def background():
        # From the coarse and sec4 steps' own files every time, never from what an earlier run of
        # this step left: with other themes, or with the background turned off, a resumed build
        # must not keep the old run's water or labels.
        os.makedirs(bg_dir, exist_ok=True)
        pairs = [(tile_sec4[c], tile_bg[c], 'sec4') for c in cells] + [(lev_roads, lev_out, 'coarse')]
        for src, _dest, step in pairs:
            if not os.path.exists(src):
                raise SystemExit('no %s; run from the %s step' % (src, step))
        for step in ('roads', 'coarse'):
            if names_dropped(step) is None:      # a work folder from before the record
                print('WARNING: no record whether the %s step left the card\'s labels out; '
                      'run from the roads step if [build] background names changed since' % step)
            elif names_dropped(step) != osm_names():
                raise SystemExit('the %s step ran with background names %s; they are %s now: run from the roads step'
                                 % (step, 'on' if names_dropped(step) else 'off', 'on' if osm_names() else 'off'))
        themes = B.get('background')
        if not themes:
            for src, dest, _step in pairs:
                shutil.copyfile(src, dest)
            print('the card keeps its own background ([build] background is not set)')
            note_detail(work, detail)
            return
        areas_file = bg_extract()
        background_apply(prof, areas_file, B, [(src, dest) for src, dest, _step in pairs],
                         detail_args(detail, [(c, None) for c in (P.country, *[q[0].country for q in partners])]))
        note_detail(work, detail)

    def bg_extract():
        return background_extract(joined_osm(), j('bg.pickle'), relations, B)

    def cameras():
        """The area's tiles after the background step, with speed and red-light cameras
        from OSM where the profile sets [build] cameras (the EU 2011 card carries its own in the
        same layer-25 points and records, and has none in Poland). Every tile is written from
        the background step's file each time, so a run again, or one with cameras turned off,
        carries nothing of an earlier run. The icons step makes the finished tiles of these."""
        for c in cells:
            if not os.path.exists(tile_bg[c]):
                raise SystemExit('no %s; run from the background step' % tile_bg[c])
        os.makedirs(cam_tiles, exist_ok=True)
        cam_dir = j('cameras')
        if os.path.isdir(cam_dir):
            shutil.rmtree(cam_dir)
        if not B.get('cameras'):
            for c in cells:
                shutil.copyfile(tile_bg[c], tile_cam[c])
            print('the profile sets no [build] cameras; the area gets no safety cameras')
            return
        os.makedirs(cam_dir)
        listed = os.path.join(cam_dir, 'cameras.json')
        box = ['--bbox', ','.join(map(str, A['bbox']))] if A.get('bbox') else []
        # inside the boundary only: beyond it the tiles keep the card's own cameras
        run(tool('extract_cameras.py'), need_osm(), listed, *box, '--relations', ','.join(map(str, A['relations'])))
        import camera_write
        with open(roads) as f:
            cams, filled = camera_write.load_cameras(listed, json.load(f), P.raw.get('roads', {}).get('speed_unit', 'km/h'))
        print('cameras: %d, %d with a speed from their road, %d of those the class default' % (
            len(cams), len(filled), sum(1 for h in filled.values() if h['source'] == 'class default')))
        made = os.path.join(cam_dir, 'out')
        os.makedirs(made)
        report, missing = camera_write.write_cameras_area(cams, bg_dir, made, P.fmt)
        for c in cells:      # a tile without a camera is the background step's as it is
            got = os.path.join(made, c + '.DAT')
            shutil.copyfile(got if os.path.exists(got) else tile_bg[c], tile_cam[c])
        shutil.rmtree(made)
        print('cameras placed: %d, outside the area tiles: %d' % (len(cams) - len(missing), len(missing)))
    def icons():
        """The area's finished tiles: the cameras step's, with facility icons (restaurants,
        hotels, hospitals, rest areas) from OSM where the profile sets [build] map_icons;
        [icons] chains gives chain outlets their own icon code (the BICON001.DAT on the card
        needs a PNG under each code). The card's own icons of those kinds inside the area's
        boundary go first. Every tile is written from the cameras step's file each time, so a
        run again, or one with the option turned off, carries nothing of an earlier run."""
        for c in cells:
            if not os.path.exists(tile_cam[c]):
                raise SystemExit('no %s; run from the cameras step' % tile_cam[c])
        icon_dir = j('icons')
        if os.path.isdir(icon_dir):
            shutil.rmtree(icon_dir)
        if not B.get('map_icons'):
            for c in cells:
                shutil.copyfile(tile_cam[c], os.path.join(outmap, c + '.DAT'))
            print('the profile sets no [build] map_icons; the area gets no facility icons')
            return
        os.makedirs(icon_dir)
        listed = os.path.join(icon_dir, 'icons.json')
        boundary = os.path.join(icon_dir, 'boundary.wkb')
        chains = os.path.join(icon_dir, 'chains.json')
        with open(chains, 'w') as f:
            json.dump(P.raw.get('icons', {}).get('chains', []), f)
        box = ['--bbox', ','.join(map(str, A['bbox']))] if A.get('bbox') else []
        # one boundary for both: the icons taken from OSM and the card's own that make way for them
        run(tool('map_icons.py'), 'extract', need_osm(), listed, '--chains', chains, *box,
            '--relations', ','.join(map(str, A['relations'])), '--boundary-out', boundary,
            *(['--plain', ','.join(P.raw['icons']['plain'])] if 'plain' in P.raw.get('icons', {}) else []))
        import map_icons
        with open(listed) as f:
            icons_list = json.load(f)
        made = os.path.join(icon_dir, 'out')
        kinds = map_icons.replaced_kinds(tuple(P.raw['icons']['plain'])) if 'plain' in P.raw.get('icons', {}) else None
        report = map_icons.write_icons_area(icons_list, cam_tiles, made, P.fmt, boundary=map_icons.load_boundary(boundary), kinds=kinds)
        for c in cells:      # a tile without an icon is the cameras step's as it is
            got = os.path.join(made, c + '.DAT')
            shutil.copyfile(got if os.path.exists(got) else tile_cam[c], os.path.join(outmap, c + '.DAT'))
        shutil.rmtree(made)
        print('icons placed: %s' % ', '.join('%s %d' % kv for kv in sorted(report.items())))


    def addr():
        if os.path.isdir(addr_dir):
            shutil.rmtree(addr_dir)
        if not has_addr:
            print('no street search for this area; the card keeps its address files')
            return
        same_base()
        # the coarse and section-4 steps rewrote the tile; the address words must still land
        for cell in own_cells:
            run(tool('shape_index.py'), 'verify', shapes[cell], os.path.join(outmap, cell + '.DAT'))
        run(tool('addr/build_addr_country.py'), addr_dir, '--profile', prof, '--area', addr_area, '--card', base, *icode_arg,
            '--shapes', *[shapes[c] for c in addr_cells], '--pbf', need_osm(),
            *(['--addresses', addresses] if addresses else []))

    def inter():
        if os.path.isdir(inter_dir):
            shutil.rmtree(inter_dir)
        if not B.get('inter'):
            print('the profile sets no [build] inter; the card keeps its intersection files')
            return
        same_base()
        # a kept tree: the crossings take each street's town from the addr step, where one ran
        ours = not streets_arg and os.path.exists(os.path.join(addr_dir, 'street_ladders.json'))
        addr_streets = ['--addr-dir', addr_dir] if ours else []
        run(tool('addr/build_inter.py'), inter_dir, '--profile', prof, '--card', base, '--roads', roads, *streets_arg, *addr_streets,
            '--tiles', *[os.path.join(outmap, c + '.DAT') for c in own_cells])

    def point():
        if os.path.isdir(point_dir):
            shutil.rmtree(point_dir)
        if not B.get('point'):
            print('the profile sets no [build] point; the card keeps its POI files')
            return
        same_base()
        os.makedirs(point_dir)
        pois = os.path.join(point_dir, 'pois.json')
        if recipe:
            shutil.copyfile(product('pois.json'), pois)
        else:
            # an extract reaches past its country; a neighbour's POI would land on the nearest road of ours
            run(tool('extract_pois.py'), need_osm(), pois, '--relations', ','.join(map(str, A['relations'])),
                *(['--genres', B['poi_genres']] if B.get('poi_genres') else []))
        if not P.fmt.refer_v5:
            if A.get('search_files'):
                # a North American card has a POINT file for each state
                for n in A['search_files']:
                    run(tool('poi_point.py'), 'rebuild', '--card', base, '--file', str(int(n)), pois, point_dir,
                        *(['--calling-code', str(B['calling_code'])] if B.get('calling_code') else []),
                        *[x for c in own_cells for x in ('--road-tile', os.path.join(outmap, c + '.DAT'))])
            else:
                # a European QY8 card resolves POINT<ordinal + 1>.DAT from ICODE001.DAT
                ladders = os.path.join(addr_dir, 'street_ladders.json')
                run(tool('poi_point.py'), 'rebuild', '--card', base, '--country', str(P.country), pois, point_dir,
                    *(['--calling-code', str(B['calling_code'])] if B.get('calling_code') else []),
                    *(['--streets', ladders] if os.path.exists(ladders) else []),
                    *[x for c in own_cells for x in ('--road-tile', os.path.join(outmap, c + '.DAT'))])
            return
        run(tool('addr/build_point.py'), point_dir, '--profile', prof, '--card', base, '--pois', pois, *icode_arg, *streets_arg,
            '--tiles', *[os.path.join(outmap, c + '.DAT') for c in own_cells])

    def zcode():
        """Postcode search (REFER001 ZCODE) merged with OSM postcodes, where the profile sets [build] zcode."""
        if os.path.isdir(zcode_dir):
            shutil.rmtree(zcode_dir)
        if not B.get('zcode'):
            print('the profile sets no [build] zcode; the card keeps its postcode files')
            return
        same_base()
        ladders = os.path.join(addr_dir, 'street_ladders.json')
        run(tool('addr/build_zcode.py'), zcode_dir, '--profile', prof, '--area', addr_area, '--card', base,
            '--pbf', need_osm(), *icode_arg, *(['--streets', ladders] if os.path.exists(ladders) else []))

    def ev():
        """Charging stations (REFER002) of the country, where the profile sets [build] ev."""
        if os.path.isdir(ev_dir):
            shutil.rmtree(ev_dir)
        if not B.get('ev'):
            print('the profile sets no [build] ev; the card keeps its charging stations')
            return
        same_base()
        os.makedirs(ev_dir)
        stations = os.path.join(ev_dir, 'stations.json')
        if recipe:
            shutil.copyfile(product('stations.json'), stations)
        else:
            run(tool('extract_ev.py'), need_osm(), stations, '--relations', ','.join(map(str, A['relations'])),
                *(['--plugs', B['ev_plugs']] if B.get('ev_plugs') else []))
        run(tool('addr/build_ev.py'), ev_dir, '--profile', prof, '--card', base, '--stations', stations, *streets_arg,
            '--tiles', *[os.path.join(outmap, c + '.DAT') for c in own_cells])

    def frway():
        """Motorway entrances and exits (REFER001 FRWAY) of the country, where the profile sets [build] frway."""
        if os.path.isdir(frway_dir):
            shutil.rmtree(frway_dir)
        if not B.get('frway'):
            print('the profile sets no [build] frway; the card keeps its motorway entrance and exit list')
            return
        same_base()
        os.makedirs(frway_dir)
        ramps = os.path.join(frway_dir, 'ramps.json')
        if recipe:
            shutil.copyfile(product('ramps.json'), ramps)
        else:
            run(tool('extract_frway.py'), need_osm(), ramps, *(['--refs', B['frway_refs']] if B.get('frway_refs') else []),
                *(['--names', B['frway_names']] if B.get('frway_names') else []))
        run(tool('addr/build_frway.py'), frway_dir, '--profile', prof, '--card', base, '--ramps', ramps, *streets_arg,
            '--tiles', *[os.path.join(outmap, c + '.DAT') for c in own_cells], '--shapes', *[shapes[c] for c in own_cells])

    def house():
        """Building-scale map (HOUSE001) rebuilt from OSM where the profile sets [build] house.

        Runs with per-building heights when [build] house_heights = true. Runs without --coast,
        so coastal cells can lose sea water polygons compared to stock (known limitation)."""
        if os.path.isdir(house_dir):
            shutil.rmtree(house_dir)
        if not B.get('house'):
            print('the profile sets no [build] house; the card keeps its building files')
            return
        if P.fmt.refer_v5:
            print('the base format %s has no HOUSE001 folder; skipping house step' % P.fmt.name)
            return
        same_base()
        os.makedirs(house_dir)
        if A.get('bbox'):
            bbox = tuple(float(v) for v in A['bbox'])
        else:
            boxes = [clarion_profile.cell_box(c) for c in own_cells]
            bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                    max(b[2] for b in boxes), max(b[3] for b in boxes))
        bbox_arg = ','.join(map(str, bbox))
        pbf = need_osm()
        pop_json = os.path.join(house_dir, 'populated.json')
        cells_json = os.path.join(house_dir, 'house_cells.json')
        run(tool('extract_landuse.py'), pbf, pop_json, '--bbox', bbox_arg, '--populated',
            '--kinds', 'populated_landuse,place')
        import house_encode
        cells_kept = sorted(house_encode.populated_cells(pop_json, house_encode.box_cells(*bbox)))
        with open(cells_json, 'w') as f:
            json.dump([list(c) for c in cells_kept], f)
        if not cells_kept:
            print('house: no populated cells in area')
            with open(os.path.join(house_dir, 'card.json'), 'w') as f:
                json.dump({'files': {}, 'index': {}}, f, indent=1)
            return
        # Extend the extraction/encoding box to cover whole HOUSE001 cells so edge files replace stock completely.
        cboxes = [house_encode.cell_geo(*c) for c in cells_kept]
        cell_bbox = (min(x for x, _y, _w, _h in cboxes),
                     min(y for _x, y, _w, _h in cboxes),
                     max(x + w for x, _y, w, _h in cboxes),
                     max(y + h for _x, y, _w, h in cboxes))
        cell_bbox_arg = ','.join(map(str, cell_bbox))
        lu_json = os.path.join(house_dir, 'landuse.json')
        run(tool('extract_landuse.py'), pbf, lu_json, '--bbox', cell_bbox_arg, '--buildings')
        run(tool('house_encode.py'), lu_json, house_dir,
            '--template', os.path.join(fac, own_cells[0] + '.DAT'),
            '--bbox', cell_bbox_arg, '--cells', cells_json, '--no-empty',
            '--dense', str(B.get('house_dense', 900)),
            '--floors', str(B.get('house_floors', 1)),
            '--stats', os.path.join(house_dir, 'stats.json'),
            *(['--heights'] if B.get('house_heights') else []),
            *(['--roads', roads] if os.path.exists(roads) else []),
            *(['--jobs', str(B['jobs'])] if B.get('jobs') else []))
        built = sorted(n for n in os.listdir(house_dir) if n.startswith('B') and n.endswith('.DAT'))
        with open(os.path.join(house_dir, 'card.json'), 'w') as f:
            json.dump({'files': {'HOUSE001/' + n: n for n in built},
                       'index': {'HOUSE001:' + n: os.path.getsize(os.path.join(house_dir, n)) for n in built}},
                      f, indent=1)

    def icode():
        """The country's area tree (regions down to settlements) written anew from OSM, where the
        profile has an [addr.tree] table: tree_osm.py reads the units and places, icode_rebuild.py
        writes them into ICODE001.DAT and ICADMnnn.DAT. The addr and point steps read the new
        tree; inter, point, ev and frway take a point's row from the addresses the addr step
        placed (street_ladders.json)."""
        if os.path.isdir(icode_dir):
            shutil.rmtree(icode_dir)
        if not want_icode:
            print('the profile has no [addr.tree]; the card keeps its area tree')
            return
        same_base()
        os.makedirs(icode_dir)
        spec = os.path.join(icode_dir, 'tree.json')
        run(tool('addr/tree_osm.py'), need_osm(), spec, '--profile', prof)
        twin = P.raw['addr']['tree'].get('twin', {}).get('suffix')
        run(tool('addr/icode_rebuild.py'), base, icode_dir, '--iso', str(P.country), '--spec', spec,
            *(['--twin-suffix', twin] if twin else []))

    def kept_search(name, d, fn):
        """A search step that is skipped while this country's product and its own cells' tiles
        are as they were (--recipe): the files point into the shapes of those cells only, and
        the coarse step's words in them move no offset."""
        def kept():
            import store, store_build
            assert recipe
            root = recipe[0]
            q = store_build.Country(P, prof, need_osm(), addresses, local, area, root)
            tiles = {c: (store.read_stamp(os.path.join(root, 'cells', c), 'tile') or {}).get('key') for c in own_cells}
            k = store.key(['search', name, q.key(), tiles, merge(P.raw, local or {}), base_key(), addr_area,
                           store_build.code(*[os.path.relpath(f, TOOLS) for f in glob.glob(os.path.join(TOOLS, 'addr', '*.py'))])])
            store.dir_step(work, 'search-' + name, k, d, fn)
        return kept

    def addr_card():
        """own_card() and the same of every joined country."""
        files, index = own_card()
        for Q, _, _, sub in others:
            more, sizes = sub['files']()
            twice = sorted(set(files) & set(more))
            if twice:
                raise SystemExit('%s and an earlier country both write %s' % (Q.name, ', '.join(twice)))
            files.update(more); index.update(sizes)
        return files, index

    def own_card():
        """What the addr, inter, point, ev and frway steps left for the card: {card path: file} and {DIR:NAME: plain
        size}. Only of the steps the profile has on: what an earlier run with ev or frway on left in
        the work folder does not go onto a card resumed with it off."""
        files, index = {}, {}
        for d, wanted, step in ((icode_dir, want_icode, 'icode'),
                                (addr_dir, has_addr, 'addr'), (inter_dir, B.get('inter'), 'inter'),
                                (point_dir, B.get('point'), 'point'),
                                (ev_dir, B.get('ev'), 'ev'),
                                (frway_dir, B.get('frway'), 'frway'),
                                (zcode_dir, B.get('zcode'), 'zcode'),
                                (house_dir, bool(B.get('house')) and not P.fmt.refer_v5, 'house')):
            if step in ('ev', 'frway', 'icode', 'zcode', 'house') and not wanted:
                continue
            try:
                with open(os.path.join(d, 'card.json')) as f:
                    m = json.load(f)
            except OSError:
                if wanted:
                    raise SystemExit('no files in %s; run from the %s step' % (d, step))
                continue
            files.update({p: os.path.join(d, n) for p, n in m['files'].items()})
            index.update(m['index'])
        return files, index

    def tiles():
        names = sorted(n for n in os.listdir(outmap) if n.startswith('B') and n.endswith('.DAT'))
        ours = [c + '.DAT' for c in cells]
        return [os.path.join(outmap, n) for n in names if n not in ours] + [os.path.join(outmap, n) for n in ours]

    def master():
        same_base()
        house_arg = []
        new_house = {p for p in addr_card()[0] if p.startswith('HOUSE001/') and p.endswith('.DAT')}
        if new_house:
            base_house = set()
            if os.path.isfile(base):
                import fatread
                with fatread.Fat32(base) as fs:
                    base_house = {p.strip('/') for p, sz, _, _ in fs.walk()
                                  if sz is not None and p.startswith('/HOUSE001/') and p.endswith('.DAT')}
            house_arg = ['--house-count', str(len(base_house | new_house))]
        run(tool('make_mmain.py'), '--profile', prof, os.path.join(fac, 'MMAIN001.DAT'), mmain, *tiles(),
            '--lev', lev_out, *house_arg,
            *(['--map-year', str(B['map_year'])] if B.get('map_year') is not None else []))

    part = out + '.partial'
    map_files = lambda: [('MAPAL001/' + os.path.basename(t), t) for t in tiles()] + \
        [('MAPAL001/LEV3456R.DAT', lev_out), ('MMAIN001.DAT', mmain)]
    written = lambda: map_files() + sorted(addr_card()[0].items())

    def finished():
        """Stop at a finished card of this name, unless --replace gives it up."""
        if os.path.exists(out) and not replace:
            raise SystemExit('%s already exists; pass --replace to write over it' % out)

    def card_step():
        if not os.path.isfile(base):
            raise SystemExit('--base must be a card image')
        finished()
        if os.path.exists(part):
            os.remove(part)
            print('removed a stale file from an earlier run:', part)
        same_base()
        # a fixed write time, so two runs stamp the image alike; set SOURCE_DATE_EPOCH to override
        os.environ.setdefault('SOURCE_DATE_EPOCH', '946684800')
        cardcopy.clone(base, part)
        run(tool('fatwrite.py'), part, '--write', *['%s=%s' % (p.replace('/', ':') if '/' in p else ':' + p, f)
                                                    for p, f in map_files()])
        packed = sorted(addr_card()[0].items())
        if packed:      # NAME.DAT.cmp is a long name, which fatwrite.py does not match
            run(tool('fatedit.py'), part, '--write', *['%s=%s' % (p.replace('/', ':'), f) for p, f in packed])
        run(tool('drstr_refresh.py'), part, *['MAPAL001:' + os.path.basename(t) for t in tiles()],
            'MAPAL001:LEV3456R.DAT', *['%s=%d' % e for e in sorted(addr_card()[1].items())])
        if B.get('version_label'):
            label_card(part, out)

    def neighbours():
        """The search files of countries that share the rebuilt cells and are not built point
        at roads that are gone: they come off the card ([build] keep_stale_search leaves them)."""
        if B.get('keep_stale_search'):
            print('[build] keep_stale_search: the neighbours\' search files stay, stale in the rebuilt cells')
            return
        if not os.path.exists(part):
            raise SystemExit('no card in progress (%s); run from the card step' % part)
        same_base()
        run(tool('stale_search.py'), part, '--listed', ','.join(str(Q.country) for Q in [P] + [o[0] for o in others]),
            '--tiles', *[os.path.join(fac, c + '.DAT') for c in cells])
        # a North American card has search files for each state: [areas.X] search_files = [25]
        own = A.get('search_files')
        if own:
            run(tool('stale_search.py'), part, '--files', ','.join(str(int(n)) for n in own),
                '--kinds', ','.join(['ADDRE', 'FRWAY'] if B.get('point') else ['ADDRE', 'POINT', 'FRWAY']))

    def font_step():
        """The letters of [build] map_letters copied into the card's map font, under the bytes
        the labels spell them with."""
        name = P.raw.get('build', {}).get('map_letters')
        if not name and P.fmt.codec != 'latin-1':
            print('no [build] map_letters: the map font stays as the base has it')
            return
        if not os.path.exists(part):
            raise SystemExit('no card in progress (%s); run from the card step' % part)
        import map_font
        try:
            # the base's slots first: a resumed build with another set, or none, keeps nothing of an earlier run
            map_font.report(name, *map_font.write_card(part, name, base=base))
        except map_font.FontError as e:
            if not name:        # no set asked for, and a card whose font this does not read: nothing to put back
                print('no [build] map_letters: the map font stays as the base has it (%s)' % e)
                return
            raise SystemExit('font step: %s' % e)

    def cws_step():
        """The server URL (and APN) written into CWS_SYS, as the generate chain does."""
        url, apn = cws
        if url is None and apn is None:
            print('no cws_url: CWS_SYS stays as the base has it')
            return
        if not os.path.exists(part):
            raise SystemExit('no card in progress (%s); run from the card step' % part)
        cws_sys.report(cws_sys.write_card(part, url, apn))

    def search_checks():
        """The checks of this country's own search files on the card in progress."""
        checks = []
        # in a cell two countries share, a reference must land on a road of its own
        land = ['--country', str(P.country)] if others or host else []
        for name in sorted(own_card()[1]):
            if not name.startswith('REFER001:'):
                continue
            fn = name.split(':')[1]
            if fn.startswith('ADDRE'):
                # every street record of the rewritten file lands on a point of its own road
                names = os.path.join(addr_dir, 'place_streets.json')
                share = P.raw.get('addr', {}).get('joined')     # [addr] joined: the check's share for this source
                other = os.path.join(addr_dir, 'other_names.json')
                checks.append((4, tool('addr_resolve.py'), part, *(['--place-streets', names] if os.path.exists(names) else []),
                               *(['--other-names', other] if os.path.exists(other) else []),
                               *(['--joined', str(share)] if share is not None else []), '--only', fn, *land))
                if country_addr:
                    checks.append((1, tool('addr_scope_check.py'), part, '--base', base, '--iso', str(P.country), *icode_arg, *scope_limits(P.raw)))
            elif fn.startswith('INTER'):
                # every crossing lands on a node both streets' shapes share
                streets = 'ADDRE' + fn[5:]       # held against the street file, where the build wrote both
                checks.append((1, tool('inter_resolve.py'), part, *(['--streets', streets] if 'REFER001:' + streets in own_card()[1] else []),
                               '--only', fn, *land))
            elif fn.startswith('POINT'):
                # every place lands on a link of our roads, and the search frames hold every place
                checks.append((1, tool('point_resolve.py'), part, '--only', fn, *land))
            elif fn.startswith('FRWAY'):
                # every entrance and exit in the rebuilt cells is a link of our roads
                checks.append((1, tool('frway_resolve.py'), part, '--cells', ','.join(own_cells), '--only', fn, *land))
        return checks

    def check():
        """The card is renamed to OUT only when every file reads back as built, the rebuilt
        cell has roads that parse, and the index, MMAIN and DATA VERSION agree."""
        import card_verify, fatread
        if not os.path.exists(part):
            raise SystemExit('no card in progress (%s); run from the card step' % part)
        finished()      # one made since the card step ran, by another build of this name
        want = {p: cardcopy.sha256(f) for p, f in written()}
        got = {}
        with fatread.Fat32(part) as fs:
            for p, sz, c, _ in fs.walk():
                if sz is not None and p.strip('/') in want:
                    h = hashlib.sha256()
                    for d in fs.chunks(c, sz):
                        h.update(d)
                    got[p.strip('/')] = h.hexdigest()
        bad = sorted(p for p in want if got.get(p) != want[p])
        if bad:
            raise SystemExit('check failed: %s do not read back as built' % ', '.join(bad))
        print('%d written files read back as built' % len(want))
        # the roads of our own rebuilt cell and coarse file; the factory tiles are never parsed
        ours = [os.path.join(outmap, c + '.DAT') for c in cells]
        # the coarse parcels of other countries are factory's and have no level-2 tile here to be held to
        lev_cells = j('LEV3456R.cells.DAT')
        run(tool('road_strip.py'), '--profile', prof, '--only-cells', ','.join(cells), lev_out, lev_cells)
        # the checks read the finished files and nothing of each other: side by side, and one that
        # fails does not hide what the others find
        checks = []      # (the GB it takes on a country of Poland's size, the command)
        checks.append((13, tool('card_check.py'), '--tiles', *ours, '--lev', lev_cells, '--roads', roads, '--profile', prof))
        # with background_level6 the background step draws level 6 (one record for the whole card) from OSM
        redrawn = ['--redrawn', '6'] if B.get('background') and B.get('background_level6') else []
        # where the base card's level 5 crosses a border of a built country, ours must too
        if recipe:
            outlines = ['%s=%s' % (q.name, q.path('inside.wkb')) for q in countries]
            extracts = [q.path('bg.pickle') for q in countries]
        else:
            outlines = ['%s=%s' % (P.name, j('bg-inside.wkb'))] * os.path.exists(j('bg-inside.wkb'))
            extracts = [j('bg.pickle')] * os.path.exists(j('bg.pickle'))
        borders = ['--borders', *outlines] if outlines and B.get('coarse_graph') else []
        checks.append((3, tool('card_check.py'), '--card', part, '--base', base, '--cells', ','.join(cells), *redrawn, *borders))
        # an end on a part a country's own extract has no way in to is the parts rule's, as in a one-country build
        lists = [q.path('cut_off.json') for q in countries] if recipe else []
        left = ['--cut-off', *lists, '--profile', prof, *[q.prof for q in countries if q.prof != prof]] if lists else []
        checks.append((9, tool('drive_check.py'), '--tiles', *ours, '--lev', lev_cells, *left))
        if osm_names() and extracts:
            # every label drawn from OSM reads as its name, letter for letter
            checks.append((4, tool('label_check.py'), '--names', *extracts, '--tiles', *ours, '--lev', lev_out,
                           '--base-tiles', *[os.path.join(fac, c + '.DAT') for c in cells],
                           '--base-lev', os.path.join(fac, 'LEV3456R.DAT'),
                           *(['--bays', B['background_bays']] if B.get('background_bays') else [])))
        checks += search_checks()
        for _, _, _, sub in others:
            checks += sub['checks']()
        run_many([c[1:] for c in checks], jobs_for(B, len(checks)), [c[0] for c in checks])
        versions = set()
        for n in os.listdir(fac):
            st = card_verify.Stamps()
            with open(os.path.join(fac, n), 'rb') as f:
                for d in iter(lambda: f.read(1 << 22), b''):
                    st.feed(d)
            versions |= st.found
        # a stock card can carry a second stamp in files this build never writes (a QY8 REFER002 at .02)
        _, info = card_verify.verify(base, min(versions), skip=('index', 'cmp_lst', 'mmain'))
        also = sorted(set().union(*(i['stamps'] for i in info.values())) - versions)
        run(tool('card_verify.py'), '--card', part, '--version', min(versions), '--skip', 'cmp_lst',
            *(['--also', *also] if also else []))
        os.replace(part, out)
        print('checked; card renamed to', out)

    search = [('addr', addr), ('inter', inter), ('point', point), ('ev', ev), ('frway', frway), ('zcode', zcode), ('house', house)]
    if recipe:
        search = [(n, kept_search(n, d, fn)) for (n, fn), d in zip(search, (addr_dir, inter_dir, point_dir, ev_dir, frway_dir, zcode_dir, house_dir))]
    if host:
        return search + [('files', own_card), ('checks', search_checks)]
    joined = [('%s.%s' % (Q.name, n), sub[n]) for Q, _, _, sub in others for n, _ in search]
    if recipe:
        import store, store_build
        root, areas_of = recipe
        countries = [store_build.Country(Q, qp, qo, qa, ql, qarea, root) for (Q, qp, qo, qa, ql), qarea in
                     zip([(P, prof, need_osm(), addresses, local)] + list(partners), areas_of)]
        cfg = merge(P.raw, local or {})
        cfg['build'] = {k: v for k, v in cfg.get('build', {}).items() if k != 'jobs'}     # how many at once changes no file
        lead = dict(prof=prof, B=B, cfg=cfg, iso=P.country, fmt=P.fmt)
        made = {c: store_build.Cell(c, countries, lead, root, j('cells'), base_key(), os.path.join(work, 'ferries.json'))
                for c in cells}

        def cell_step(c):
            def fn():
                same_base()
                made[c].steps(run, os.path.join(fac, c + '.DAT'), background_apply)()
            return fn

        def join_all():
            """Every country's roads as one, for the coarse file and the checks, and what that
            decided about the ferries, which the cells take (their own join sees too few countries)."""
            for q in countries:
                q.need('roads')
            def fn(part):
                plan, joined = os.path.join(part, 'ferries.json'), os.path.join(part, 'roads.json')
                sets = [q.path('roads.json') for q in countries]
                run(tool('roads_join.py'), '--cells', ','.join(cells), '--ferries', plan, joined, *sets)
                size = os.path.getsize(plan)
                run(tool('ferry_calls.py'), plan, joined)
                if os.path.getsize(plan) != size:
                    # the plan changed: the card's roads are joined by it, as each cell's are
                    run(tool('roads_join.py'), '--plan', plan, joined, *sets)
                run(tool('roads_join.py'), '--turns', os.path.join(part, 'turns.json'), *[q.path('turns.json') for q in countries])
            store.step(work, 'join', store.key(['join', cells, [q.keys['roads'] for q in countries],
                                                 store_build.code('roads_join.py', 'ferry_calls.py')]),
                       ['roads.json', 'turns.json', 'ferries.json'], fn)

        def strip_lev():
            same_base()
            for n in sorted(os.listdir(fac)):
                if n.endswith('.DAT') and n not in ('MMAIN001.DAT', 'LEV3456R.DAT') and n[:-4] not in made:
                    shutil.copyfile(os.path.join(fac, n), os.path.join(outmap, n))
            run(tool('road_strip.py'), '--profile', prof, '--cells', ','.join(cells), os.path.join(fac, 'LEV3456R.DAT'), levs)

        def inside_all():
            path = j('bg-inside.wkb')
            for q in countries:
                q.need('bg')
            store_build.union_wkb([q.path('inside.wkb') for q in countries], path)
            return path

        def coarse_all():
            """The cells' tiles copied from the store, then the coarse file from all of them; with
            the graph on, its words and flags go into those copies."""
            for c in cells:
                if not store.done(made[c].dir, 'tile', made[c].key()):
                    raise SystemExit('cell %s is not built with today\'s inputs; run step cell.%s' % (c, c))
                store.publish(made[c].tile(), os.path.join(outmap, c + '.DAT'))
            graph = [x for c in cells for x in ('--l2-tile', os.path.join(outmap, c + '.DAT'))] if B.get('coarse_graph') else []
            drop = ['--drop-names', inside_all()] if osm_names() else []
            run(tool('lev_add_roads.py'), '--profile', prof, '--cells', ','.join(cells), *graph, *drop, levs, lev_roads, roads)
            shutil.copyfile(lev_roads, lev_out)
            names_dropped('roads', bool(drop))
            names_dropped('coarse', bool(drop))

        def background_lev():
            """The coarse file's background from every country's shapes; the cells drew theirs."""
            if not B.get('background'):
                shutil.copyfile(lev_roads, lev_out)
                print('the card keeps its own background ([build] background is not set)')
                note_detail(work, detail)
                return
            for q in countries:
                q.need('bg')
            def fn(part):
                run(tool('bg_osm.py'), 'merge', os.path.join(part, 'bg.pickle'), *[q.path('bg.pickle') for q in countries])
            store.step(work, 'bg', store.key(['bg', [q.keys['bg'] for q in countries], store_build.code('bg_osm.py')]),
                       ['bg.pickle'], fn)
            background_apply(prof, j('bg.pickle'), B, [(lev_roads, lev_out)],
                             detail_args(detail, [(q.iso, q.path('inside.wkb')) for q in countries]))
            note_detail(work, detail)

        return [('factory', factory), *[('country.' + q.name, q.steps(run)) for q in countries],
                ('join', join_all), *[('cell.' + c, cell_step(c)) for c in cells], ('strip', strip_lev),
                ('coarse', coarse_all), ('background', background_lev), ('icode', icode),
                *search, *joined, ('master', master), ('card', card_step), ('neighbours', neighbours),
                ('font', font_step), ('cws', cws_step), ('check', check)]
    return [('factory', factory), ('osm', osm_step), ('strip', strip), ('roads', roads_step),
            ('coarse', coarse), ('sec4', sec4), ('background', background), ('cameras', cameras), ('icons', icons), ('icode', icode),
            *search, *joined, ('master', master), ('card', card_step), ('neighbours', neighbours),
            ('font', font_step), ('cws', cws_step), ('check', check)]


def join_partners(spec, base, work):
    """--join PROFILE:PBF[:CSV],... as what area_steps takes: (profile, its path, extract,
    addresses, its local table) for each."""
    out = []
    for one in (spec or '').split(','):
        if not one: continue
        name, pbf, *csv = one.split(':')
        Q = clarion_profile.load(name)
        if build_mode(Q) != 'area':
            raise SystemExit('--join %s: not an area-mode profile' % name)
        Q, qprof = profile_with_cells(Q, Q.path, base, work)
        out.append((Q, qprof, os.path.abspath(expand(pbf)), os.path.abspath(expand(csv[0])) if csv else None,
                    load_local(Q, None)))
    return out


def consent_ok(code, output):
    """The consent tool exits 1 and says "already patched" for a card that carries the patch;
    anything else but 0 is a failure."""
    return code == 0 or (code == 1 and 'already patched' in output)


def generate_label_check(work, tiles, themes, bays=None):
    """label_check.py's arguments for a generate build, [] when its background draws no names:
    the card's files in WORK/check against the extract, the files before the background step
    (the cards step's sea names) as --before."""
    if 'names' not in (themes or '').split(','):
        return []
    extract = os.path.join(work, 'bg', 'bg.pickle')
    if not os.path.exists(extract):
        raise SystemExit('check failed: no background extract (%s); run from the background step' % extract)
    at = lambda d, n: os.path.join(work, *d, n + '.DAT')
    return ['--names', extract, '--tiles', *[at(['check'], n) for n in tiles], '--lev', at(['check'], 'LEV3456R'),
            '--before-tiles', *[at(['bg', 'in'], n) for n in tiles], '--before-lev', at(['bg', 'in'], 'LEV3456R'),
            *(['--bays', bays] if bays else [])]


# the post steps of the full chain, appended to the manifest only when each one succeeds
CHAIN = ('poi_apply', 'build_poicap-icons', 'build_poicap-addr')
# the step that writes each record of a manifest's post_steps
STEP_OF = {'poi_apply': 'poi', 'build_poicap-icons': 'icons', 'build_poicap-addr': 'addr', 'bg_osm': 'background',
           'me0_consent': 'consent', 'cws_sys': 'cws', 'version_label': 'label'}


def chain_needed(full, background, consent, cws, label):
    """The post steps a card must have had before it is named: the chain's own, and each one
    the profile and the unit turn on. full: built from OSM, not from another card's map."""
    return [*(CHAIN if full else ()), *(['bg_osm'] if full and background else []), *(['me0_consent'] if consent else []),
            *(['cws_sys'] if cws else []), *(['version_label'] if label else [])]


def chain_problems(m, card_sha, needed):
    """Why the card in progress is not what the last step of its chain wrote, or []."""
    post = m.get('post_steps', [])
    names = [s['name'] for s in post]
    bad = ['%s never finished (the %s step)' % (n, STEP_OF[n]) for n in needed if n not in names]
    if post and post[-1]['image_sha256'] != card_sha:
        bad.append('the card is not the image %s wrote' % post[-1]['name'])
    return bad


class AreaConfig(TypedDict):
    relations: list[Any]
    cells: list[str]
    bbox: list[float]


class GenerateConfig(TypedDict):
    """The JSON the generator tools read; the profile tables stay as parsed from TOML."""
    units: dict[str, dict[str, Any]]
    cells: Any
    sec4_cells: list[str]
    areas: dict[str, AreaConfig]
    dealer: Any
    road_tiles: list[str]
    data: dict[str, str]
    cameras: bool
    speed_unit: str
    poi_genres: str | None
    fuel_brands: dict[str, int] | None
    card_naming: dict[str, Any]
    cards_log: str
    poicap: dict[str, Any]
    roads_poc: dict[str, Any]
    addr: dict[str, Any]
    allow_leftovers: list[str]
    cws_url: str | None
    cws_apn: str | None
    profile: str


def fuel_brands(B):
    """[build.fuel_brands], or None; an exit on a table the genre list cannot carry."""
    t = B.get('fuel_brands')
    if not t:
        return None
    if not B.get('poi_genres'):
        raise SystemExit('[build.fuel_brands] needs [build] poi_genres: without it no petrol station is on the card')
    if any(type(c) is not int or not 401 <= c <= 499 for c in t.values()) or len(set(t.values())) != len(t):
        raise SystemExit('[build.fuel_brands]: each chain takes a code of its own from 401 to 499')
    if any(n != n.strip().upper() or not n for n in t):
        raise SystemExit('[build.fuel_brands]: names in capitals, as the card writes them')
    return dict(t)


def make_config(P, local, cells, base, osm, work) -> GenerateConfig:
    """The JSON config the generator tools read, from the profile and the local file."""
    raw = merge(P.raw, local)
    B = raw.get('build', {})
    if 'poi_python' in B:
        raise SystemExit('[build] poi_python is gone: every step runs under the interpreter running '
                         'build.py; remove it from the profile or the local file')
    gone = [k for k, there in (('[data] cameras', 'cameras' in raw.get('data', {})),
                               ('[camera_speed_fallback]', 'camera_speed_fallback' in raw),
                               ('[build] allow_missing_speed', 'allow_missing_speed' in B)) if there]
    if gone:
        raise SystemExit('%s: gone, the cards step extracts the cameras from the OSM extract and a camera '
                         'with no speed takes its road\'s; remove it from the profile or the local file '
                         '([build] cameras = false turns cameras off)' % ', '.join(gone))
    root = os.path.dirname(os.path.dirname(P.path))

    def path(p):
        p = expand(p)
        return p if os.path.isabs(p) or '$' in p else os.path.join(root, p)

    def need(table, key=None):
        """A table the generate chain cannot run without, or a clear exit naming it."""
        t = raw.get(table)
        if key is not None:
            t = (t or {}).get(key)
        if t is None:
            raise SystemExit('profile %s (with its local file) has no %s' % (
                P.name, '[%s] %s' % (table, key) if key else '[%s] table' % table))
        return t

    data = {k: path(v) for k, v in need('data').items()}
    if osm: data['pbf'] = os.path.abspath(osm)
    units = {}
    for u, c in need('units').items():
        units[u] = dict(c, icode=c.get('icode') or os.path.abspath(base))
    cfg = GenerateConfig(
        units=units, cells=cells, sec4_cells=need('build', 'sec4_cells'),
        areas={n: AreaConfig(relations=a['relations'], cells=a['cells'], bbox=a['bbox'])
               for n, a in need('areas').items()},
        dealer=raw.get('dealer'), road_tiles=need('build', 'road_tiles'), data=data,
        cameras=bool(B.get('cameras', True)), speed_unit=raw.get('roads', {}).get('speed_unit', 'km/h'),
        poi_genres=B.get('poi_genres'), fuel_brands=fuel_brands(B),
        card_naming=need('card_naming'),
        cards_log=need('build', 'cards_log'), poicap=need('poicap'),
        roads_poc=need('roads_poc'), addr=need('addr'), allow_leftovers=B.get('allow_leftovers', []),
        cws_url=raw.get('cws_url'), cws_apn=raw.get('cws_apn'), profile=P.path)
    return cfg


def poi_check_args(card, cfg, areas, work, stage):
    """poi_check.py's arguments for a generated card: its POINT file, genre list and icons
    against the OSM places of the built areas. stage is the icons step's folder."""
    pois = os.path.join(stage, 'pois_%s.json' % ('capital' if areas == ['capital'] else 'area'))
    relations = sorted({r for a in areas for r in cfg['areas'][a]['relations']})
    return ['--card', card, *[os.path.join(work, 'check', n + '.DAT') for n in cfg['road_tiles']], '--pois', pois,
            *(['--fold', cfg['poicap']['fold']] if cfg['poicap'].get('fold') else []),
            *(['--genres', cfg['poi_genres']] if cfg['poi_genres'] else []),
            *(['--fuel-brands', json.dumps(cfg['fuel_brands'])] if cfg['fuel_brands'] else []),
            *(['--calling-code', str(cfg['poicap']['calling_code'])] if cfg['poicap'].get('calling_code') else []),
            '--osm', cfg['data']['pbf'], '--relations', ','.join(map(str, relations))]


def generate_steps(P, prof, base, out, work, areas, osm, local, args):
    """The steps for a profile in generate mode: the chain every Iceland card is built by."""
    B = merge(P.raw, local).get('build', {})    # the local file's [build] wins
    detail = coarse_detail(B)
    cfg = make_config(P, local, P.cells, base, osm, work)
    naming = cfg['card_naming']
    pattern = re.compile(r'%s-(\d{3})-(%s)-(.+)\.img$' % (naming['prefix'], '|'.join(naming['units'])))
    m = pattern.match(os.path.basename(out))
    if not m or os.path.basename(os.path.dirname(out)) != 'builds':
        raise SystemExit('--out must be CARDS/builds/%s-NNN-%s-SLUG.img' % (naming['prefix'], '|'.join(naming['units'])))
    number, unit, slug = int(m.group(1)), m.group(2), m.group(3)
    label_name(B, out)
    cards = os.path.dirname(os.path.dirname(out))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    manifest = out[:-4] + '.manifest.json'
    # the card is built under .partial names and renamed only after the check step passes
    part, mpart = out + '.partial', manifest + '.partial'
    area_arg = areas or ','.join(cfg['areas'])
    stage = args.get('stage') or os.path.join(work, 'stage')
    version = cfg['units'][unit]['version']
    conf = os.path.join(work, 'config', P.name + '.json')
    env = dict(os.environ, O2C_CONFIG=conf, CARDS_DIR=cards, OSM2CLARION=HERE,
               SOURCE_DATE_EPOCH=os.environ.get('SOURCE_DATE_EPOCH', '946684800'))
    py = sys.executable
    # the address and POI steps stamp the unit's DATA VERSION into what they write
    env_v = dict(env, CLARION_DATA_VERSION=version)
    s1, s2 = (os.path.join(stage, '%s-%s.img' % (k, unit)) for k in ('s1', 's2'))
    consent_required = cfg['units'][unit].get('consent') == 'required'

    def stamp(name, cmd, target):
        run(py, tool('buildstamp.py'), 'post-step', mpart, name, cmd, target, env=env_v)

    def prep():
        os.makedirs(os.path.dirname(conf), exist_ok=True)
        with open(conf, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)

    def cards_step():
        prep()
        shutil.rmtree(os.path.join(work, 'bg', 'in'), ignore_errors=True)      # a new card has new tiles
        cmd = [py, tool('build_gen_lev.py'), '--config', conf, '--unit', unit, '--slug', slug, work, '--reuse',
               '--number', str(number), '--base', base, '--area', area_arg]
        if B.get('landuse'): cmd += ['--landuse', B['landuse']]
        # one background source: with [build] background set, the box stays for --house but nothing is drawn from it
        if B.get('landuse') and B.get('background'): cmd += ['--no-landuse-draw']
        if B.get('house'): cmd += ['--house']
        if B.get('house_heights'): cmd += ['--house-heights']
        cmd += ['--write', args.get('write') or B['write']]
        if B.get('coarse_graph'): cmd += ['--coarse-graph']
        if B.get('signposts'): cmd += ['--signposts']
        cmd += ['--what', args.get('what') or slug, '--partial']
        run(*cmd, env=env)
        if not os.path.exists(part):
            raise SystemExit('the build wrote another card than %s' % part)

    def fresh(name):
        """A stage dir emptied first, so nothing from an earlier build reaches this card."""
        d = os.path.join(stage, name)
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
        return d

    def poi():
        if 'bg_osm' in post_names():
            raise SystemExit('the card has its background already, and this step would add to those tiles; '
                             'run from the cards step')
        os.makedirs(stage, exist_ok=True)
        fresh('poi-' + unit)
        run(py, tool('poi_apply.py'), '--config', conf, work, part, os.path.join(stage, 'poi-' + unit),
            env=env_v)
        stamp('poi_apply', '%s %s' % (work, out), part)
        with open(os.path.join(stage, 'poi-' + unit, 'applied.json')) as f:
            buildstamp.set_fields(mpart, **json.load(f))
        shutil.move(part, s1)    # the stage dir may be on another volume than the card

    def poicap(src, dst, workdir, *extra):
        run(py, tool('build_poicap.py'), '--config', conf, '--area', area_arg, *extra,
            '--osm2clarion', HERE, '--base', src, '--out', dst,
            '--workdir', fresh(workdir), env=env_v)

    def icons():
        poicap(s1, s2, 'poicap-' + unit, '--allow-placeholder-refs')
        stamp('build_poicap-icons', '--area %s --allow-placeholder-refs' % area_arg, s2)

    def addr():
        shapes = sorted(glob.glob(os.path.join(work, 'rd', '*.shapes.json')))
        poicap(s2, part, 'addr-' + unit, '--house-ranges', 'ALL', '--all-streets', '--shapes', *shapes,
               '--addresses', cfg['data']['addresses'], '--postcodes', cfg['data']['postcodes'])
        for f in (s1, s2):
            if os.path.exists(f): os.remove(f)
        stamp('build_poicap-addr', '--area %s --house-ranges ALL --all-streets' % area_arg, part)

    def consent():
        cmd = cfg['units'][unit].get('consent_cmd')
        if not cmd:
            if consent_required:
                raise SystemExit('unit %s needs consent_cmd: the profile sets consent = "required"' % unit)
            print('no consent_cmd for %s: no consent patch' % unit)
            buildstamp.set_fields(mpart, consent='none')
            return
        cmd = expand(cmd).replace('{img}', shlex.quote(part))
        print('\n$', cmd, flush=True)
        r = subprocess.run(cmd, shell=True, env=env_v, capture_output=True, text=True)
        print(r.stdout + r.stderr, end='')
        if not consent_ok(r.returncode, r.stdout + r.stderr):
            raise SystemExit('consent step failed (exit %d)' % r.returncode)
        stamp('me0_consent', cfg['units'][unit]['consent_cmd'], part)
        buildstamp.set_fields(mpart, consent='ran')

    def cws_values():
        u = cfg['units'][unit]
        return u.get('cws_url', cfg.get('cws_url')), u.get('cws_apn', cfg.get('cws_apn'))

    def cws():
        """The server URL (and APN) from the local file, written into CWS_SYS; a unit's own value wins."""
        url, apn = cws_values()
        if url is None and apn is None:
            print('no cws_url for %s: CWS_SYS stays as the base has it' % unit)
            return
        cws_sys.report(cws_sys.write_card(part, url, apn))
        # the values stay out of the manifest; it records which fields were set
        stamp('cws_sys', ' '.join(n for n, v in (('url', url), ('apn', apn)) if v is not None), part)

    def map_step():
        prep()
        run(py, tool('build_gen_lev.py'), '--config', conf, '--unit', unit, '--slug', slug, work,
            '--number', str(number), '--base', base, '--map-from', args['map-from'],
            '--what', args.get('what') or slug, '--partial', env=env)
        if not os.path.exists(part):
            raise SystemExit('the build wrote another card than %s' % part)

    def restamp_step():
        prep()
        run(py, tool('build_gen_lev.py'), '--config', conf, '--unit', unit, '--slug', slug, work,
            '--number', str(number), '--base', base, '--restamp-from', args['restamp-from'],
            '--what', args.get('what') or slug, '--partial', env=env)
        if not os.path.exists(part):
            raise SystemExit('the build wrote another card than %s' % part)

    def finish():
        """Rename and log a checked card; each part is safe to repeat after a kill."""
        if os.path.exists(mpart):
            os.replace(mpart, manifest)
        if os.path.exists(part):
            os.replace(part, out)
        print('checked; card renamed to', out)
        import cards_log
        cards_log.add(os.path.join(cards, cfg['cards_log']), number, unit, slug, args.get('what') or slug,
                      base, cards)
        with open(manifest) as f:
            m = json.load(f)
        src = args.get('map-from') or args.get('restamp-from')
        print('cameras=%s dealer=%s consent=%s' % (m.get('cameras', 'as on ' + str(src)),
                                                   m.get('dealer', 'as on ' + str(src)), m.get('consent')))

    def check():
        if os.path.exists(part) and os.path.exists(out):
            raise SystemExit('both %s and %s exist; a finished card is never replaced' % (part, out))
        # the manifest is renamed only once the check has passed, so a run killed after that
        # left only the card's rename or the log row to do
        if not os.path.exists(mpart) and os.path.exists(manifest) and (os.path.exists(part) or os.path.exists(out)):
            print('the check passed on an earlier run; finishing its rename and log row')
            return finish()
        if not os.path.exists(part):
            raise SystemExit('no card in progress (%s); run from the start' % part)
        prep()      # card_verify reads the register through the config
        buildstamp.set_fields(mpart, deps=buildstamp.deps())
        card_sha = cardcopy.sha256(part)
        print(card_sha, part)
        with open(mpart) as f:
            m = json.load(f)
        full = not (args.get('map-from') or args.get('restamp-from'))
        bad = chain_problems(m, card_sha, chain_needed(full, B.get('background'), cfg['units'][unit].get('consent_cmd'),
                                                       any(v is not None for v in cws_values()), B.get('version_label')))
        if consent_required and m.get('consent') != 'ran':
            bad.append('unit %s needs the consent step, which did not run' % unit)
        if bad:
            raise SystemExit('check failed: ' + '; '.join(bad))
        # a card made from another card's map has no roads.json of its own to be held against
        ways = os.path.join(work, 'roads', 'roads.json')
        cut = os.path.join(work, 'roads', 'cut_off.json')
        # (GB it may take, command); these only read, so they can run side by side
        checks = [(1, tool('card_check.py'), '--card', part, '--cells', ','.join(cfg['road_tiles']), '--profile', prof,
                   *(['--roads', ways] if full and os.path.exists(ways) else []),
                   *(['--prev', args['prev']] if args.get('prev') else [])),
                  (1, tool('drive_check.py'), '--card', part, '--profile', prof,
                   *(['--cut-off', cut] if full and os.path.exists(cut) else []))]
        if full:
            shutil.rmtree(os.path.join(work, 'check'), ignore_errors=True)
            card_files(part, os.path.join(work, 'check'))
            checks.append((1, tool('poi_check.py'), *poi_check_args(part, cfg, area_arg.split(','), work,
                                                                    os.path.join(stage, 'poicap-' + unit))))
        labels = generate_label_check(work, cfg['road_tiles'], B.get('background'), B.get('background_bays')) if full else []
        if labels:
            checks.append((4, tool('label_check.py'), *labels))
        jobs = jobs_for(B, len(checks))
        if jobs < 2:
            for c in checks:
                run(py, *c[1:], env=env)
        else:
            # piped output is UTF-8 on both ends, whatever the console's code page
            run_many([(py, *c[1:]) for c in checks], jobs, [c[0] for c in checks],
                     env=dict(env, PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1'))
        groups = (args.get('write') or B['write']).split(',')
        towns = ['--towns'] if args.get('map-from') or args.get('restamp-from') or 'addr' in groups else []
        run(py, tool('card_verify.py'), '--card', part, '--version', version, *towns, '--manifest', mpart,
            '--allow-new', *cfg['allow_leftovers'], env=env)
        finish()

    def post_names():
        if not os.path.exists(mpart):
            return []
        with open(mpart) as f:
            return [s['name'] for s in json.load(f).get('post_steps', [])]

    def background():
        """bg_osm.py on the card's road tiles and coarse file as the addr step left them, written
        back onto the card. The files are read off the card once and kept (bg/in): a later run
        draws from them, never from what an earlier run drew."""
        names = [*cfg['road_tiles'], 'LEV3456R']
        src, dest = (os.path.join(work, 'bg', d) for d in ('in', 'out'))
        whole = os.path.join(src, 'whole')      # there once every file of bg/in is
        kept = os.path.exists(whole)
        if not kept and 'bg_osm' in post_names():
            raise SystemExit('the card has a background already and %s does not hold the tiles from before it; '
                             'run from the cards step' % src)
        if not kept and not B.get('background'):
            print('no [build] background: the card keeps what the cards step drew')
            return
        os.environ.update(O2C_CONFIG=conf, CARDS_DIR=cards)     # build_gen_lev reads its config on import
        import build_gen_lev as gl

        def put(d):
            exp = {}
            for n in names:
                with open(os.path.join(d, n + '.DAT'), 'rb') as f: data = f.read()
                exp['MAPAL001/%s.DAT' % n] = (data, None, len(data))
            if os.path.exists(mpart):       # the files written here take the background and the label with them
                buildstamp.drop_post_steps(mpart, ('bg_osm', 'version_label'))
            gl.assemble(part, exp, ['lev', 'tiles'])

        if not B.get('background'):
            put(src)
            print('no [build] background: the card has the tiles from before an earlier run\'s background again')
            stamp('bg_osm_off', '', part)
            note_detail(work, detail)
            return
        if not kept:
            shutil.rmtree(src, ignore_errors=True)
            os.makedirs(src)
            for n in names:
                gl.extract(part, 'MAPAL001/%s.DAT' % n, os.path.join(src, n + '.DAT'))
            open(whole, 'w').close()
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest)
        relations = sorted({r for a in cfg['areas'].values() for r in a['relations']}, key=str)
        areas_file = background_extract(need_osm(), os.path.join(work, 'bg', 'bg.pickle'), relations, B)
        background_apply(prof, areas_file, B, [(os.path.join(src, n + '.DAT'), os.path.join(dest, n + '.DAT')) for n in names],
                         detail_args(detail, [(P.country, None)]))
        note_detail(work, detail)
        put(dest)
        stamp('bg_osm', B['background'], part)

    def need_osm():
        path = osm or cfg['data']['pbf']
        if not os.path.exists(path):
            raise SystemExit('no OSM extract: pass --osm FILE.osm.pbf')
        return path

    def label():
        if not B.get('version_label'):
            return
        text = label_card(part, out)
        if os.path.exists(mpart):
            stamp('version_label', text, part)

    def clear_stale(plan_names):
        """A run that makes the card refuses a finished one and removes a half-made one."""
        if not {'cards', 'map', 'restamp'} & set(plan_names):
            # a checked card with its rename or log row left undone is finished by the check step
            if not any(os.path.exists(p) for p in (part, s1, s2)) and not ('check' in plan_names and os.path.exists(out)):
                raise SystemExit('no card in progress (%s); run from the start' % part)
            return
        if os.path.exists(out):
            raise SystemExit('%s already exists; pick the next number' % out)
        for p in (part, mpart, s1, s2):
            if os.path.exists(p):
                os.remove(p)
                print('removed a stale file from an earlier run:', p)

    if args.get('map-from'):
        return [('prep', prep), ('map', map_step), ('consent', consent), ('cws', cws), ('label', label), ('check', check)], clear_stale
    if args.get('restamp-from'):
        return [('prep', prep), ('restamp', restamp_step), ('consent', consent), ('cws', cws), ('label', label), ('check', check)], clear_stale
    return [('prep', prep), ('cards', cards_step), ('poi', poi), ('icons', icons), ('addr', addr),
            ('background', background), ('consent', consent), ('cws', cws), ('label', label), ('check', check)], clear_stale


def start_checks(profile, args):
    """The quick doctor checks; a failure stops the build before any work is done."""
    import doctor
    given = dict(args, **({'profile': profile} if profile else {}))
    given['no-extract'] = bool(args.get('map-from') or args.get('restamp-from'))
    text, failed = doctor.quick(given, sys.modules[__name__])
    if text:
        print(text)
    if failed:
        raise SystemExit('stopped by the checks above; fix them, or pass --no-doctor to build anyway')


# What each build kind reads of the local file: generate through make_config, area its [build]
# table, the CWS values and the unit tables of --units. Every other table comes from the profile
# file alone, which is the one the tools are given.
LOCAL_READ = {'generate': ('build', 'data', 'units', 'areas', 'dealer', 'poicap', 'roads_poc', 'addr', 'card_naming',
                           'cws_url', 'cws_apn'),
              'area': ('build', 'units', 'card_naming', 'cws_url', 'cws_apn')}
# [build] keys that only one kind's steps read
KIND_KEYS = {'generate': ('landuse', 'write', 'road_tiles', 'sec4_cells', 'cards_log', 'allow_leftovers',
                          'fuel_brands'),
             'area': ('inter', 'point', 'ev', 'frway', 'zcode', 'map_icons', 'sec4', 'keep_names', 'turn_restrictions', 'map_year')}
PROFILE_ONLY = ('map_letters', 'plain_letters', 'list_letters')     # read with the format, from the profile file
# [build] keys a joined cell takes from the first country, whatever the others' profiles say
LEAD_KEYS = ('keep_names', 'upper_names', 'turn_restrictions', 'coarse_graph', 'sec4', 'signposts', 'background',
             'background_border', 'background_level6', 'background_bays', 'coarse_detail', 'map_year')


def unread_settings(mode, raw, local):
    """One line for each group of settings that this build kind does not read."""
    other = 'generate' if mode == 'area' else 'area'
    notes = []
    lost = ['[%s]' % k if isinstance(v, dict) else k for k, v in sorted(local.items())
            if k not in LOCAL_READ[mode] and k != 'roads']
    # generate mode takes the speed unit from a local [roads], and nothing else of it
    lost += ['[roads] ' + k for k in sorted(local.get('roads', {})) if mode == 'area' or k != 'speed_unit']
    lost += ['[build] ' + k for k in PROFILE_ONLY if k in local.get('build', {})]
    if lost:
        notes.append('the local file\'s %s: not read in %s mode, which takes %s from the profile file alone'
                     % (', '.join(lost), mode, 'it' if len(lost) == 1 else 'them'))
    merged = merge(raw, local)
    keys = [k for k in KIND_KEYS[other] if k in merged.get('build', {})]
    if keys:
        notes.append('[build] %s: read in %s mode only; this %s build does nothing with %s'
                     % (', '.join(keys), other, mode, 'it' if len(keys) == 1 else 'them'))
    units = sorted(u for u, c in merged.get('units', {}).items() if 'consent' in c or 'consent_cmd' in c)
    if mode == 'area' and units:
        notes.append('[units.%s] consent: area mode has no consent step' % ', '.join(units))
    return notes


def as_toml(v):
    return 'nothing' if v is None else json.dumps(v, ensure_ascii=False)


def lead_settings(lead, others):
    """One line for each [build] key a joined country sets otherwise than the first: the cells
    are built with the first country's. lead, others: (name, [build] table)."""
    notes = []
    for name, B in others:
        for k in LEAD_KEYS:
            unset = 'light' if k == 'coarse_detail' else None
            theirs, ours = B.get(k, unset), lead[1].get(k, unset)
            if theirs != ours:
                notes.append('%s sets [build] %s to %s; the cells are built with %s\'s, %s'
                             % (name, k, as_toml(theirs), lead[0], as_toml(ours)))
    return notes


def setting_notes(mode, P, local, path, partners=()):
    """Print what of the profile and the local file this build does not use."""
    named = P.build.get('local')
    notes = []
    if not path and named and not os.path.exists(P.resolve(expand(named))):
        notes.append('the profile\'s local file %s is not there; the build goes on without it' % named)
    notes += unread_settings(mode, P.raw, local)
    for Q, _prof, _osm, _addr, qlocal in partners:
        notes += ['%s: %s' % (Q.name, n) for n in unread_settings(mode, Q.raw, qlocal)]
    notes += lead_settings((P.name, merge(P.raw, local).get('build', {})),
                           [(Q.name, merge(Q.raw, qlocal).get('build', {})) for Q, _prof, _osm, _addr, qlocal in partners])
    for n in notes:
        print('note:', n)


def untested_note(P):
    """Say so when the profile is marked untested, as a generated QY8 country update is."""
    if P.build.get('untested'):
        print('note: profile %s is untested on this unit series. Check the card on the unit before you rely on it.'
              % P.name)


def build_mode(P):
    """The profile's build mode, refused where the chain cannot write the profile's format."""
    mode = P.build.get('mode')
    if mode not in ('generate', 'area'):
        raise SystemExit('profile %s sets no [build] mode (generate or area)' % P.name)
    # the background, coarse, camera, badge and POI steps of generate mode write QY8 records only
    if mode == 'generate' and P.fmt.name != 'x08-03':
        raise SystemExit('profile %s: generate mode writes x08-03 (QY8) cards only, not %s' % (P.name, P.fmt.name))
    return mode


def load_local(P, path):
    """The local TOML as a table: --local, else the profile's `local`; {} when that file is missing."""
    lp = path or P.build.get('local')
    if not lp:
        return {}
    lp = P.resolve(expand(lp))
    if os.path.exists(lp):
        import tomllib
        with open(lp, 'rb') as f:
            return tomllib.load(f)
    if path:
        raise SystemExit('no such local file: %s' % lp)
    return {}


FLAGS = ('--base', '--out', '--work', '--osm', '--addresses', '--addr-area', '--area', '--local', '--join', '--what', '--prev',
         '--stage', '--write', '--map-from', '--restamp-from', '--from', '--only', '--units')
PER_CARD = ('map-from', 'restamp-from', 'from', 'only', 'stage', 'prev')
# flags only one mode's chain reads
MODE_FLAGS = {'area': ('addresses', 'addr-area', 'join', 'replace'),
              'generate': ('what', 'prev', 'stage', 'write', 'map-from', 'restamp-from')}


def check_flags(mode, args):
    """Refuse a flag the mode's chain does not read: an ignored --map-from would start a full build."""
    other = 'generate' if mode == 'area' else 'area'
    bad = ['--' + k for k in MODE_FLAGS[other] if k in args]
    if bad:
        raise SystemExit('%s: the profile builds in %s mode, which does not read %s; %s for %s mode'
                         % (', '.join(bad), mode, 'it' if len(bad) == 1 else 'them',
                            'it is' if len(bad) == 1 else 'they are', other))


def unit_plan(P, args, units):
    """(unit, base, out, work, extra arguments) for each unit of --units, or a SystemExit before anything runs."""
    raw = merge(P.raw, load_local(P, args.get('local')))
    known = raw.get('card_naming', {}).get('units', [])
    if not known:
        raise SystemExit('profile %s has no [card_naming] units, so --units has nothing to name' % P.name)
    bad = [u for u in units if u not in known]
    if bad or len(set(units)) != len(units) or not units:
        raise SystemExit('--units takes distinct names from %s, got %s' % (','.join(known), ','.join(units) or 'none'))
    out = os.path.abspath(expand(args['out']))
    stem, ext = os.path.splitext(os.path.basename(out))
    if '{unit}' in stem:
        names = {u: stem.replace('{unit}', u) for u in units}
    else:
        found = re.findall(r'(?<=-)(%s)(?=-)' % '|'.join(known), stem)
        if len(found) != 1:
            raise SystemExit('--out needs {unit}, or one unit name between hyphens, for --units: %s' % stem)
        names = {u: re.sub(r'(?<=-)%s(?=-)' % found[0], u, stem) for u in units}
    plan = []
    for i, u in enumerate(units):
        base = (args.get('base') if i == 0 else None) or raw.get('units', {}).get(u, {}).get('base')
        if not base:
            raise SystemExit('no base card for %s: set [units.%s] base in the local file%s' % (
                u, u, ' or pass --base' if i == 0 else ''))
        base = os.path.abspath(expand(base))
        if not os.path.isfile(base):
            raise SystemExit('base card for %s is not a file: %s' % (u, base))
        card = os.path.join(os.path.dirname(out), names[u] + ext)
        if os.path.exists(card) or os.path.exists(card + '.partial'):
            raise SystemExit('%s already exists; pick the next number' % card)
        work = os.path.abspath(expand(args['work'])) if args.get('work') else os.path.abspath('build')
        plan.append((u, base, card, os.path.join(work, names[u])))
    return plan


def build_units(profile, argv, args, skip_doctor=False):
    """One build.py per unit: the first in full, the rest restamped from it. With --restamp-from,
    every unit is restamped from that card and none is built in full."""
    P = clarion_profile.load(profile) if profile else clarion_profile.default()
    clash = [k for k in PER_CARD if k in args and k != 'restamp-from']
    if clash or '--list' in argv or argv or 'out' not in args:
        raise SystemExit(('--units cannot take --%s\n\n' % ', --'.join(clash) if clash else '') + (__doc__ or ''))
    mode = build_mode(P)
    check_flags(mode, args)
    units = [u for u in args['units'].split(',') if u]
    plan = unit_plan(P, args, units)
    keep = [(f, args[f[2:]]) for f in ('--osm', '--addresses', '--addr-area', '--area', '--local', '--what', '--write')
            if f[2:] in args]
    first = plan[0][2]
    if 'restamp-from' in args:
        first = os.path.abspath(expand(args['restamp-from']))
        if not os.path.isfile(first):
            raise SystemExit('--restamp-from is not a file: %s' % first)
    for u, base, card, work in plan:
        cmd = [sys.executable, os.path.join(HERE, 'build.py'), *(['--profile', profile] if profile else []),
               '--base', base, '--out', card, '--work', work]
        for f, v in keep:
            cmd += [f, v]
        if skip_doctor:
            cmd.append('--no-doctor')
        if card != first and mode == 'generate':     # area mode has no restamp; each card is built in full
            cmd += ['--restamp-from', first]
        print('\n######## %s' % u, flush=True)
        print('+', ' '.join(shlex.quote(c) for c in cmd), flush=True)
        r = subprocess.run(cmd)
        if r.returncode:
            raise SystemExit('unit %s failed (exit %d); nothing after it was built' % (u, r.returncode))
    print('\nall units done: %s' % ', '.join(c for _, _, c, _ in plan))


def main():
    argv = sys.argv[1:]
    if argv[:1] == ['doctor']:
        import doctor
        sys.exit(doctor.main(argv[1:], sys.modules[__name__]))
    if argv[:1] == ['init']:
        import wizard
        sys.exit(wizard.run(argv[1:], sys.modules[__name__]))
    import cli_help; cli_help.help_exit(__doc__)
    skip_doctor = '--no-doctor' in argv
    replace = '--replace' in argv
    argv = [a for a in argv if a not in ('--no-doctor', '--replace')]
    if '--recipe' in argv:
        return build_recipe(argv, skip_doctor, replace)
    profile = argv[argv.index('--profile') + 1] if '--profile' in argv else None
    if replace and '--units' in argv:
        raise SystemExit('--replace writes over one card; --units makes a card for each unit under a new name')
    if '--units' in argv:
        rest = list(argv)
        if profile:
            i = rest.index('--profile'); del rest[i:i + 2]
        args = {}
        for flag in FLAGS:
            if flag in rest:
                i = rest.index(flag)
                args[flag[2:]] = rest[i + 1]
                del rest[i:i + 2]
        return build_units(profile, rest, args, skip_doctor)
    P = clarion_profile.take_arg(argv)
    args = {}
    for flag in FLAGS[:-1]:
        if flag in argv:
            i = argv.index(flag)
            args[flag[2:]] = argv[i + 1]
            del argv[i:i + 2]
    mode = build_mode(P)
    check_flags(mode, dict(args, replace=True) if replace else args)
    names = GENERATE_STEPS if mode == 'generate' else AREA_STEPS
    if '--list' in argv:
        short = [k for k in ('map-from', 'restamp-from') if k in args]
        if short and mode == 'generate':
            names = ['prep', short[0].split('-')[0], 'consent', 'cws', 'label', 'check']
        print('\n'.join(names))
        return
    if argv or 'base' not in args or 'out' not in args:
        raise SystemExit(__doc__ or '')
    need_deps()
    if not skip_doctor:
        start_checks(profile, args)
    untested_note(P)
    base, out = os.path.abspath(expand(args['base'])), os.path.abspath(expand(args['out']))
    work = os.path.abspath(expand(args.get('work') or os.path.join('build', os.path.basename(out)[:-4])))
    os.makedirs(work, exist_ok=True)
    P, prof = profile_with_cells(P, P.path or 'default', base, work)
    before = None
    local = load_local(P, args.get('local'))
    if mode == 'area':
        partners = join_partners(args.get('join'), base, work)
        setting_notes(mode, P, local, args.get('local'), partners)
        plan = area_steps(P, prof, base, out, work, args.get('area'), args.get('osm'),
                          args.get('addresses') and os.path.abspath(expand(args['addresses'])),
                          args.get('addr-area'), cws=area_cws(P, args), local=local,
                          partners=partners, replace=replace)
    else:
        setting_notes(mode, P, local, args.get('local'))
        plan, before = generate_steps(P, prof, base, out, work, args.get('area'), args.get('osm'), local, args)
    check_detail(work, coarse_detail(merge(P.raw, local).get('build', {})), plan, args)
    run_plan(plan, args, out, before)


def run_plan(plan, args, out, before=None):
    """The steps of the plan, or the one of --only, or those from --from on."""
    names = [n for n, _ in plan]    # --map-from and --restamp-from run a shorter chain
    if 'only' in args:
        plan = [(n, f) for n, f in plan if n == args['only']] or sys.exit(
            'no step %r (have: %s)' % (args['only'], ', '.join(names)))
    elif 'from' in args:
        if args['from'] not in names: raise SystemExit('no step %r (have: %s)' % (args['from'], ', '.join(names)))
        plan = plan[names.index(args['from']):]
    if before:
        before([n for n, _ in plan])
    for name, fn in plan:
        print('\n===== %s' % name, flush=True)
        fn()
    print('\ndone. %s' % out)


RECIPE_FLAGS = ('--recipe', '--base', '--out', '--work', '--store', '--from', '--only')


def build_recipe(argv, skip_doctor=False, replace=False):
    """build.py --recipe FILE: the countries the recipe lists, each built once into the store,
    the cells from them, then the card (store_build.py)."""
    import store_build
    args = {}
    for flag in RECIPE_FLAGS:
        if flag in argv:
            i = argv.index(flag)
            args[flag[2:]] = argv[i + 1]
            del argv[i:i + 2]
    listing = '--list' in argv
    if listing: argv.remove('--list')
    one = args.get('only', '')[8:] if args.get('only', '').startswith('country.') else None
    if argv or ('out' not in args and not one):
        raise SystemExit(__doc__ or '')
    import tomllib
    with open(args['recipe'], 'rb') as f:
        top = tomllib.load(f)
    rel = lambda p: os.path.join(os.path.dirname(os.path.abspath(args['recipe'])), expand(p))
    base = os.path.abspath(expand(args['base'])) if 'base' in args else top.get('base') and rel(top['base'])
    root = os.path.abspath(expand(args['store'])) if 'store' in args else top.get('store') and rel(top['store'])
    if one and root:
        return build_country(args, one, base, root, listing)
    if not base or not root:
        raise SystemExit('the recipe sets no base or store, and none is passed (--base, --store)')
    out = os.path.abspath(expand(args['out']))
    work = os.path.abspath(expand(args.get('work') or os.path.join('build', os.path.basename(out)[:-4])))
    os.makedirs(work, exist_ok=True)
    _, entries = store_build.load_recipe(args['recipe'], clarion_profile.load,
                                         lambda Q, p: profile_with_cells(Q, p, base, work), load_local)
    for Q, *_ in entries:
        if build_mode(Q) != 'area':
            raise SystemExit('recipe: %s is not an area-mode profile' % Q.name)
        if 'tree' in Q.raw.get('addr', {}):
            raise SystemExit('recipe: %s has an [addr.tree], which rewrites the one area tree file; not joined yet' % Q.name)
    P, prof, osm, addresses, local, area = entries[0]
    if 'jobs' in top:       # the recipe's own [build] jobs, over the first profile's
        local = merge(local, {'build': {'jobs': top['jobs']}})
    if not listing:
        need_deps()
        if not skip_doctor:
            start_checks(prof, dict(base=base, out=out, work=work, **({'osm': osm} if osm else {})))
    raw = merge(P.raw, local)
    if not listing:
        setting_notes('area', P, local, True, [e[:5] for e in entries[1:]])
    plan = area_steps(P, prof, base, out, work, area, osm, addresses, None, cws=(raw.get('cws_url'), raw.get('cws_apn')),
                      local=local, partners=[e[:5] for e in entries[1:]], recipe=(root, [e[5] for e in entries]),
                      replace=replace)
    if listing:
        print('\n'.join(n for n, _ in plan))
        return
    check_detail(work, coarse_detail(raw.get('build', {})), plan, args)
    jobs = int(merge(P.raw, local).get('build', {}).get('jobs') or 1)
    if 'only' in args or jobs < 2:
        return run_plan(plan, args, out)
    me = [sys.executable, os.path.join(HERE, 'build.py'), '--recipe', os.path.abspath(args['recipe']), '--out', out,
          '--work', work, '--base', base, '--store', root, '--no-doctor']
    run_plan(cells_side_by_side(plan, args.get('from'), me, jobs), {}, out)


def build_country(args, name, base, root, listing):
    """--recipe FILE --only country.NAME: that country's product alone, so a machine without the
    other countries' extracts, or the base card when the profile lists its cells, can build it."""
    import store_build
    out = args.get('out')
    work = os.path.abspath(expand(args.get('work') or os.path.join(
        'build', os.path.basename(out)[:-4] if out else os.path.splitext(os.path.basename(args['recipe']))[0])))
    _, entries = store_build.load_recipe(args['recipe'], clarion_profile.load,
                                         lambda Q, p: profile_with_cells(Q, p, base, work), load_local, only=name)
    Q, prof, osm, addresses, local, area = entries[0]
    if build_mode(Q) != 'area':
        raise SystemExit('recipe: %s is not an area-mode profile' % Q.name)
    if listing:
        print('country.' + name)
        return
    need_deps()
    q = store_build.Country(Q, prof, osm, addresses, local, area, root)
    print('\n===== country.%s' % name, flush=True)
    q.steps(run)()
    print('\ndone. %s' % q.dir)


def cells_side_by_side(plan, start, me, jobs):
    """The plan from step `start` on, its cell steps made one that runs each cell in a build.py
    of its own (me + --only cell.X), `jobs` at once: one that fails leaves the others to finish."""
    names = [n for n, _ in plan]
    if start:
        if start not in names: raise SystemExit('no step %r (have: %s)' % (start, ', '.join(names)))
        plan = plan[names.index(start):]
    cells = [n for n, _ in plan if n.startswith('cell.')]
    def all_cells():
        run_many([me + ['--only', c] for c in cells], jobs, [6] * len(cells))     # rd_build peaks at 6 GB on a dense cell
    grouped, put = [], False
    for n, fn in plan:
        if not n.startswith('cell.'):
            grouped.append((n, fn))
        elif not put:
            grouped.append(('cells %s' % ','.join(c[5:] for c in cells), all_cells)); put = True
    return grouped


if __name__ == '__main__':
    main()
