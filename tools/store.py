# SPDX-License-Identifier: GPL-3.0-or-later
"""Products kept between builds, each with a stamp of what it was made from.

A step of a product writes its files into a folder of its own, then they move into place and
its stamp file is written: NAME.stamp holds the key of its
inputs and the size of every file it wrote. A later run with the same key finds the stamp and
the files and skips the step; a run killed half way left no stamp, so the step runs again.
A step whose key changed drops its stamp before it starts.

The store may lie on an SMB share, where a rename onto a file that something still holds open
is refused (EBUSY): replace() tries again for a while, and a file that holds the same bytes
already is left alone.
"""
import errno
import hashlib
import json
import os
import shutil
import time

BUSY = (errno.EBUSY, errno.EACCES, errno.EPERM, errno.ETXTBSY)
TRIES = 8


def key(obj):
    """A short hash of anything JSON can hold."""
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def file_key(path):
    """A file as an input: its path, size and time. Cheap on a share; a copy with a new time
    counts as changed, which only costs a rebuild."""
    st = os.stat(path)
    return [os.path.abspath(path), st.st_size, st.st_mtime_ns]


def code_key(*paths):
    """The hash of the tool files a step runs."""
    h = hashlib.sha1()
    for p in paths:
        with open(p, 'rb') as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def same_file(a, b):
    if not (os.path.exists(a) and os.path.exists(b)) or os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, 'rb') as f, open(b, 'rb') as g:
        while True:
            x, y = f.read(1 << 22), g.read(1 << 22)
            if x != y:
                return False
            if not x:
                return True


def replace(src, dst, tries=TRIES, wait=0.5):
    """os.replace(src, dst), tried again while the share says the file is busy. When dst holds
    the same bytes already, src goes and dst stays."""
    for n in range(tries):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            if e.errno not in BUSY:
                raise
            if same_file(src, dst):
                os.remove(src)
                return
            if n == tries - 1:
                raise
            time.sleep(wait * 2 ** n)


def write(path, data):
    """data to path through a .tmp; a file that holds it already is only touched."""
    if os.path.exists(path) and os.path.getsize(path) == len(data):
        with open(path, 'rb') as f:
            if f.read() == data:
                os.utime(path)
                return
    with open(path + '.tmp', 'wb') as f:
        f.write(data)
    replace(path + '.tmp', path)


def publish(src, dst):
    """A copy of src at dst, through a .tmp beside dst; nothing is written when dst has its bytes."""
    if same_file(src, dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst + '.tmp')
    replace(dst + '.tmp', dst)


def read_stamp(folder, name):
    try:
        with open(os.path.join(folder, name + '.stamp')) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def done(folder, name, k):
    """Whether step `name` in folder finished with key k, its files still there at their sizes."""
    st = read_stamp(folder, name)
    if not st or st.get('key') != k:
        return False
    return all(os.path.exists(os.path.join(folder, f)) and os.path.getsize(os.path.join(folder, f)) == n
               for f, n in st['files'].items())


def step(folder, name, k, files, fn, say=print):
    """Run fn(part) unless step `name` finished with key k. fn writes the files named into the
    folder `part`, which starts empty; they are moved into folder one by one, and the stamp
    goes last. Returns k, for what is made from this step to put in its own key."""
    if done(folder, name, k):
        say('%s/%s: done already (%s)' % (os.path.basename(folder), name, k))
        return k
    os.makedirs(folder, exist_ok=True)
    stamp = os.path.join(folder, name + '.stamp')
    if os.path.exists(stamp):
        os.remove(stamp)
    part = os.path.join(folder, '.part-' + name)
    shutil.rmtree(part, ignore_errors=True)
    os.makedirs(part)
    fn(part)
    missing = [f for f in files if not os.path.exists(os.path.join(part, f))]
    if missing:
        raise SystemExit('%s/%s wrote no %s' % (folder, name, ', '.join(missing)))
    for f in files:
        replace(os.path.join(part, f), os.path.join(folder, f))
    shutil.rmtree(part, ignore_errors=True)
    write(stamp, json.dumps(dict(key=k, files={f: os.path.getsize(os.path.join(folder, f)) for f in files}),
                            indent=1).encode())
    return k


def dir_step(folder, name, k, outdir, fn, say=print):
    """step() for a fn that writes a whole folder itself (outdir, inside folder): the stamp
    lists every file there when fn is done."""
    if done(folder, name, k):
        say('%s: done already (%s)' % (name, k))
        return k
    stamp = os.path.join(folder, name + '.stamp')
    if os.path.exists(stamp):
        os.remove(stamp)
    fn()
    files = {}
    for top, _dirs, names in os.walk(outdir):
        for n in names:
            p = os.path.join(top, n)
            files[os.path.relpath(p, folder)] = os.path.getsize(p)
    write(stamp, json.dumps(dict(key=k, files=files), indent=1).encode())
    return k
