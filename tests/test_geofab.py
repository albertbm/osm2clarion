# SPDX-License-Identifier: GPL-3.0-or-later
"""geofab: country to extract from a saved index, and a resumable download with a hash check."""
import hashlib
import io
import os
import sys
import tempfile
import unittest
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import geofab

INDEX = os.path.join(ROOT, 'tests', 'fixtures', 'geofabrik-index.json')


def read(path):
    with open(path, 'rb') as f:
        return f.read()


class FakeResponse(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeServer:
    """Serves one body with Range support, and its .md5 file. `breaks` cuts the first reply short."""

    def __init__(self, body, md5=None, ranges=True, breaks=None):
        self.body = body
        self.md5 = md5 or hashlib.md5(body).hexdigest()
        self.ranges = ranges
        self.breaks = breaks
        self.requests = []

    def __call__(self, req, timeout=None):
        u = req if isinstance(req, str) else req.full_url
        rng = None if isinstance(req, str) else req.headers.get('Range')
        self.requests.append((u, req.get_method() if not isinstance(req, str) else 'GET', rng))
        if u.endswith('.md5'):
            return FakeResponse(('%s  x-latest.osm.pbf\n' % self.md5).encode())
        if getattr(req, 'method', None) == 'HEAD':
            return FakeResponse(b'', headers={'Content-Length': str(len(self.body))})
        if rng and self.ranges:
            start = int(rng.split('=')[1].rstrip('-'))
            return FakeResponse(self.body[start:], 206)
        data = self.body
        if self.breaks:
            data, self.breaks = data[:self.breaks], None
        return FakeResponse(data)


class TestLookup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = geofab.load_index(INDEX)

    def test_iso_code_gives_the_extract_path(self):
        self.assertEqual(geofab.path(geofab.find(self.features, 'FI')), 'europe/finland/finland-latest.osm.pbf')
        self.assertEqual(geofab.path(geofab.find(self.features, 'is')), 'europe/iceland/iceland-latest.osm.pbf')

    def test_id_and_name_work(self):
        self.assertEqual(geofab.find(self.features, 'finland')['properties']['id'], 'finland')
        self.assertEqual(geofab.find(self.features, 'Faroe Islands')['properties']['id'], 'faroe-islands')

    def test_name_only_extracts(self):
        f = geofab.find(self.features, 'Great Britain')
        self.assertEqual(geofab.path(f), 'europe/great-britain/great-britain-latest.osm.pbf')

    def test_uk_means_the_united_kingdom_file(self):
        self.assertEqual(geofab.find(self.features, 'UK')['properties']['id'], 'united-kingdom')

    def test_greenland_sits_under_north_america(self):
        self.assertTrue(geofab.path(geofab.find(self.features, 'GL')).startswith('north-america/'))

    def test_unknown_code_is_an_error(self):
        with self.assertRaises(geofab.GeofabError):
            geofab.find(self.features, 'ZZ')

    def test_ambiguous_match_names_the_candidates(self):
        dup = self.features + [self.features[0]]
        with self.assertRaises(geofab.GeofabError) as e:
            geofab.find(dup, self.features[0]['properties']['id'])
        self.assertIn(self.features[0]['properties']['id'], str(e.exception))

    def test_size_comes_from_the_index_when_it_has_one(self):
        f = geofab.find(self.features, 'IS')
        self.assertIsNone(geofab.size(f))
        f = {'properties': dict(f['properties'], size=70_000_000)}
        self.assertEqual(geofab.size(f), 70_000_000)

    def test_remote_size_reads_content_length(self):
        srv = FakeServer(b'x' * 1234)
        self.assertEqual(geofab.remote_size('http://h/x-latest.osm.pbf', srv), 1234)


class TestIndexCache(unittest.TestCase):
    def test_fresh_copy_is_kept_and_a_stale_one_refetched(self):
        with open(INDEX, 'rb') as f:
            body = f.read()
        calls = []

        def opener(u, timeout=None):
            calls.append(u)
            return FakeResponse(body)
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'sub', 'index.json')
            geofab.fetch_index(dest, opener)
            self.assertEqual(len(calls), 1)
            now = os.path.getmtime(dest)
            geofab.fetch_index(dest, opener, now=now + 3600)
            self.assertEqual(len(calls), 1)
            geofab.fetch_index(dest, opener, now=now + 2 * 86400)
            self.assertEqual(len(calls), 2)

    def test_a_cut_off_index_does_not_replace_the_old_one(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'index.json')
            with open(dest, 'w') as f:
                f.write('{"features": []}')
            with self.assertRaises(ValueError):
                geofab.fetch_index(dest, lambda u, timeout=None: FakeResponse(b'{"feat'), now=os.path.getmtime(dest) + 9e5)
            self.assertEqual(read(dest), b'{"features": []}')


class TestDownload(unittest.TestCase):
    BODY = bytes(range(256)) * 40

    def test_plain_download_checks_the_hash(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'x.osm.pbf')
            geofab.download('http://h/x-latest.osm.pbf', dest, FakeServer(self.BODY))
            self.assertEqual(read(dest), self.BODY)
            self.assertFalse(os.path.exists(dest + '.part'))

    def test_resumes_from_a_part_file(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'x.osm.pbf')
            with open(dest + '.part', 'wb') as f:
                f.write(self.BODY[:1000])
            srv = FakeServer(self.BODY)
            geofab.download('http://h/x-latest.osm.pbf', dest, srv)
            self.assertEqual(read(dest), self.BODY)
            self.assertEqual(srv.requests[-1][2], 'bytes=1000-')

    def test_server_without_ranges_starts_over(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'x.osm.pbf')
            with open(dest + '.part', 'wb') as f:
                f.write(self.BODY[:1000])
            geofab.download('http://h/x-latest.osm.pbf', dest, FakeServer(self.BODY, ranges=False))
            self.assertEqual(read(dest), self.BODY)

    def test_bad_hash_removes_the_part_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'x.osm.pbf')
            with self.assertRaises(geofab.GeofabError):
                geofab.download('http://h/x-latest.osm.pbf', dest, FakeServer(self.BODY, md5='0' * 32))
            self.assertEqual(os.listdir(d), [])

    def test_never_overwrites_an_existing_file(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, 'mine.osm.pbf')
            with open(dest, 'wb') as f:
                f.write(b'mine')
            srv = FakeServer(self.BODY)
            with self.assertRaises(geofab.GeofabError):
                geofab.download('http://h/x-latest.osm.pbf', dest, srv)
            self.assertEqual(read(dest), b'mine')
            self.assertEqual(srv.requests, [])

    def test_progress_reports_bytes_done(self):
        seen = []
        with tempfile.TemporaryDirectory() as d:
            geofab.download('http://h/x-latest.osm.pbf', os.path.join(d, 'x'), FakeServer(self.BODY), seen.append)
        self.assertEqual(seen[-1], len(self.BODY))


if __name__ == '__main__':
    unittest.main()
