#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""register_csv: Kartverket's and DAR's downloads into the common address CSV, on synthetic rows."""
import csv
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))
import addr_sources  # noqa: E402
import register_csv  # noqa: E402

KV_HEADER = ('lokalid;kommunenummer;kommunenavn;adressetype;adressetilleggsnavn;adressetilleggsnavnKilde;adressekode;'
             'adressenavn;nummer;bokstav;gardsnummer;bruksnummer;festenummer;undernummer;adresseTekst;'
             'adresseTekstUtenAdressetilleggsnavn;EPSG-kode;Nord;Øst;postnummer;poststed')
KV_ROWS = [
    '11089940;1119;HÅ;matrikkeladresse;Øvrabø;matrikkeladressenavn;;;;;124;1;;;Øvrabø, 124/1;124/1;4258;58.538031;5.905859;4375;HELLVIK',
    '10855461;4010;SILJAN;vegadresse;;;1100;Grorudveien;88;b;;;;;Grorudveien 88B;Grorudveien 88B;4258;59.320199;9.664788;3748;Siljan',
    '10855462;4010;SILJAN;vegadresse;;;1100;Grorudveien;;;;;;;;;4258;59.32;9.66;3748;SILJAN',
]
DAR_HEADER = 'x,y,number,street,unit,postcode,city,district,region'
DAR_ROWS = [
    '694893.90978782,6086800.46860094,41A,Vestergade,2 tv,4850,Stubbekøbing,,Region Sjælland',
    '694893.90978782,6086800.46860094,41A,Vestergade,1 th,4850,Stubbekøbing,,Region Sjælland',
    '590573.6531541426,6135883.243767985,68,Hospitalsringen,,5260,Odense S,,Region Syddanmark',
    '590573.6531541426,6135883.243767985,,Hospitalsringen,,5260,Odense S,,Region Syddanmark',
]


def run(kind, header, rows, zipped=False):
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, 'in.csv')
        text = '\ufeff' + '\n'.join([header] + rows) + '\n'
        if zipped:
            src = os.path.join(d, 'in.zip')
            with zipfile.ZipFile(src, 'w') as z:
                z.writestr('dir/', '')
                z.writestr('dir/data.csv', text.encode('utf-8'))
        else:
            Path(src).write_text(text, encoding='utf-8')
        out = os.path.join(d, 'out.csv')
        n = register_csv.convert(kind, src, out)
        with open(out, encoding='utf-8', newline='') as f:
            got = list(csv.DictReader(f))
        assert len(got) == n
        return got, list(addr_sources.ryhti_addresses(out))


class TestProjection(unittest.TestCase):
    def test_matches_proj(self):
        # pyproj's EPSG:25832 -> EPSG:4326 for the same points, to 1e-8 degrees
        for (e, n), (lon, lat) in (((694893.90978782, 6086800.46860094), (12.03890382, 54.89017879)),
                                   ((441000.0, 6400000.0), (8.00904704, 57.73824292)),
                                   ((870000.0, 6120000.0), (14.80026034, 55.08832666))):
            got = register_csv.utm_to_lonlat(e, n)
            self.assertAlmostEqual(got[0], lon, places=7)
            self.assertAlmostEqual(got[1], lat, places=7)


class TestKartverket(unittest.TestCase):
    def test_street_addresses_only(self):
        rows, read = run('kartverket', KV_HEADER, KV_ROWS, zipped=True)
        self.assertEqual([r['address_key'] for r in rows], ['10855461'])
        self.assertEqual(read, [dict(street='Grorudveien', dative='', svf='4010', num='88', letter='B', post=3748,
                                     lat=59.320199, lon=9.664788, town='SILJAN', street_swe='')])

    def test_refuses_a_projected_file(self):
        with self.assertRaises(SystemExit):
            run('kartverket', KV_HEADER, [KV_ROWS[1].replace(';4258;', ';25833;')])


class TestDar(unittest.TestCase):
    def test_one_row_per_entrance(self):
        rows, read = run('dar', DAR_HEADER, DAR_ROWS)
        self.assertEqual([(r['street'], r['number'], r['letter'], r['town']) for r in rows],
                         [('Vestergade', '41', 'A', 'STUBBEKØBING'), ('Hospitalsringen', '68', '', 'ODENSE S')])
        self.assertEqual(read[0]['svf'], '')        # the build keys it by OSM boundary
        self.assertAlmostEqual(read[0]['lat'], 54.8901788, places=6)
        self.assertAlmostEqual(read[0]['lon'], 12.0389038, places=6)


class TestCli(unittest.TestCase):
    def test_usage(self):
        with self.assertRaises(SystemExit):
            register_csv.main(['nope', 'a', 'b'])
        with self.assertRaises(SystemExit), unittest.mock.patch('sys.stdout', io.StringIO()):
            register_csv.main(['dar'])


if __name__ == '__main__':
    unittest.main()
