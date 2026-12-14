#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Find a country's Geofabrik extract and download it.

    geofab.py FI [--index FILE]       print the extract's name and URL

The index is Geofabrik's index-v1.json. `fetch_index` saves a copy and reuses it for a day.
The caller asks the user before `download` runs; nothing here prompts.
"""
import hashlib
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

INDEX_URL = 'https://download.geofabrik.de/index-v1.json'
HOST = 'https://download.geofabrik.de/'
MAX_AGE = 24 * 3600
CHUNK = 1 << 20
# Geofabrik tags Great Britain by name only; the UK file is the one with an ISO code
ALIASES = {'UK': 'GB'}


class GeofabError(Exception):
    """A lookup or download that cannot go on."""


def load_index(path):
    """The index's features: dicts with properties and a geometry."""
    with open(path, encoding='utf-8') as f:
        return json.load(f)['features']


def _norm(s):
    return ''.join(c for c in s.lower() if c.isalnum())


def find(features, query):
    """The one feature that an ISO alpha-2 code, an id or a name names. GeofabError when none
    or several match, listing the several."""
    q = query.strip()
    code = ALIASES.get(q.upper(), q.upper())
    hits = [f for f in features if code in f['properties'].get('iso3166-1:alpha2', [])]
    if not hits:
        n = _norm(q)
        hits = [f for f in features if n in (_norm(f['properties']['id']), _norm(f['properties']['name']))]
    if not hits:
        raise GeofabError('no Geofabrik extract for %r' % query)
    if len(hits) > 1:
        raise GeofabError('%r matches %s' % (query, ', '.join(f['properties']['id'] for f in hits)))
    return hits[0]


def url(feature):
    return feature['properties']['urls']['pbf']


def path(feature):
    """The extract's path on the server, such as europe/finland-latest.osm.pbf."""
    u = url(feature)
    return u[len(HOST):] if u.startswith(HOST) else u


def size(feature):
    """Bytes, when the index carries a size; None otherwise (the standard index does not)."""
    n = feature['properties'].get('size')
    return int(n) if n else None


def remote_size(u, opener=urllib.request.urlopen):
    """Content-Length of a URL from a HEAD request, or None."""
    req = urllib.request.Request(u, method='HEAD')
    with opener(req, timeout=30) as r:
        n = r.headers.get('Content-Length')
    return int(n) if n else None


def fetch_index(dest, opener=urllib.request.urlopen, now=None, max_age=MAX_AGE):
    """Save the index at dest unless a copy newer than max_age is there. Returns dest."""
    now = time.time() if now is None else now
    if os.path.exists(dest) and now - os.path.getmtime(dest) < max_age:
        return dest
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + '.part'
    with opener(INDEX_URL, timeout=60) as r, open(part, 'wb') as f:
        f.write(r.read())
    with open(part, encoding='utf-8') as f:
        json.load(f)      # a cut-off file must not replace a good one
    os.replace(part, dest)
    return dest


def md5_of(file):
    h = hashlib.md5()
    with open(file, 'rb') as f:
        for block in iter(lambda: f.read(CHUNK), b''):
            h.update(block)
    return h.hexdigest()


def remote_md5(u, opener=urllib.request.urlopen):
    """The hash in the .md5 file beside an extract ('hash  name' on one line)."""
    with opener(u + '.md5', timeout=30) as r:
        return r.read().decode('ascii', 'replace').split()[0].lower()


def download(u, dest, opener=urllib.request.urlopen, progress=None):
    """Fetch u to dest, resuming a .part file from an earlier try, and check the md5.
    Never replaces an existing dest. On a hash mismatch the .part file is deleted."""
    if os.path.exists(dest):
        raise GeofabError('%s exists; not overwriting it' % dest)
    want = remote_md5(u, opener)
    part = dest + '.part'
    have = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(u, headers={'Range': 'bytes=%d-' % have} if have else {})
    with opener(req, timeout=60) as r:
        status = getattr(r, 'status', 200)
        if have and status != 206:
            have = 0            # the server ignored the range: start over
        with open(part, 'ab' if have else 'wb') as f:
            done = have
            for block in iter(lambda: r.read(CHUNK), b''):
                f.write(block)
                done += len(block)
                if progress:
                    progress(done)
    got = md5_of(part)
    if got != want:
        os.remove(part)
        raise GeofabError('md5 mismatch for %s: got %s, expected %s' % (u, got, want))
    os.rename(part, dest)
    return dest


def main(argv):
    import cli_help
    cli_help.help_exit(__doc__)
    argv = list(argv)
    index = None
    if '--index' in argv:
        i = argv.index('--index')
        index = argv[i + 1]
        del argv[i:i + 2]
    if len(argv) != 1:
        raise SystemExit((__doc__ or '').strip().splitlines()[2].strip())
    if index is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        index = fetch_index(os.path.join(root, 'build', 'geofabrik-index.json'))
    try:
        f = find(load_index(index), argv[0])
    except GeofabError as e:
        raise SystemExit(str(e))
    print(f['properties']['name'], url(f))


if __name__ == '__main__':
    main(sys.argv[1:])
