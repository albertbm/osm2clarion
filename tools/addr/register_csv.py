#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn a national address register's download into the address CSV pull_ryhti writes, which
addr_sources reads for register = "ryhti", "kartverket" or "dar".

usage: register_csv.py kartverket IN.zip|IN.csv OUT.csv
       register_csv.py dar IN.zip|IN.csv OUT.csv

kartverket: Kartverket's "Matrikkelen - Adresse" CSV in EPSG:4258, the whole country in one
  file (Basisdata_0000_Norge_4258_MatrikkelenAdresse_CSV.zip from nedlasting.geonorge.no).
  CC BY 4.0, credit "Kartverket". Street addresses only: a matrikkeladresse has no street.
  The town is the postal town (poststed), the municipality the kommunenummer.
dar: Danmarks Adresseregister as OpenAddresses' dk_addresses.csv (x, y in EPSG:25832, one row
  per flat). CC BY 4.0, credit "Klimadatastyrelsen". Flats of one entrance become one row.
  The rows carry no municipality, so the build takes it from the OSM boundaries.
"""
import csv
import io
import math
import os
import sys
import zipfile
from collections.abc import Iterable, Iterator

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from addr_sources import split_housenumber  # noqa: E402

COLUMNS = ('address_key building_key street street_swe number number2 letter letter2 '
           'postcode town municipality lat lon').split()


def utm_to_lonlat(e, n, zone=32):
    """ETRS89 / UTM easting and northing to (lon, lat) in degrees, Krüger's series on GRS80."""
    a, f, k0 = 6378137.0, 1 / 298.257222101, 0.9996
    m = f / (2 - f)
    big_a = a / (1 + m) * (1 + m ** 2 / 4 + m ** 4 / 64)
    beta = (m / 2 - 2 * m ** 2 / 3 + 37 * m ** 3 / 96, m ** 2 / 48 + m ** 3 / 15, 17 * m ** 3 / 480)
    delta = (2 * m - 2 * m ** 2 / 3 - 2 * m ** 3, 7 * m ** 2 / 3 - 8 * m ** 3 / 5, 56 * m ** 3 / 15)
    xi = n / (k0 * big_a)
    eta = (e - 500000.0) / (k0 * big_a)
    xi1 = xi - sum(b * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, b in enumerate(beta, 1))
    eta1 = eta - sum(b * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, b in enumerate(beta, 1))
    chi = math.asin(math.sin(xi1) / math.cosh(eta1))
    lat = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(delta, 1))
    lon = math.radians(zone * 6 - 183) + math.atan2(math.sinh(eta1), math.cos(xi1))
    return math.degrees(lon), math.degrees(lat)


def open_csv(path):
    """A text stream of the CSV, or of the one CSV inside a zip."""
    if zipfile.is_zipfile(path):
        z = zipfile.ZipFile(path)
        names = [n for n in z.namelist() if n.lower().endswith('.csv') and not n.startswith('__MACOSX')]
        if len(names) != 1:
            raise SystemExit('%s: %d CSV files inside, want one' % (path, len(names)))
        return io.TextIOWrapper(z.open(names[0]), encoding='utf-8-sig', newline='')
    return open(path, encoding='utf-8-sig', newline='')


def kartverket(rows: Iterable[dict]) -> Iterator[list]:
    for r in rows:
        if r['adressetype'] != 'vegadresse' or not r['adressenavn'].strip() or not r['nummer'].strip():
            continue
        if r['EPSG-kode'] != '4258':
            raise SystemExit('row %s is in EPSG:%s; download the 4258 file' % (r['lokalid'], r['EPSG-kode']))
        yield [r['lokalid'], '', r['adressenavn'].strip(), '', r['nummer'].strip(), '', r['bokstav'].strip().upper(), '',
               r['postnummer'].strip(), r['poststed'].strip().upper(), r['kommunenummer'].strip(),
               r['Nord'], r['Øst']]


def dar(rows: Iterable[dict]) -> Iterator[list]:
    seen = set()
    for r in rows:
        street = r['street'].strip()
        hn = split_housenumber(r['number'])
        if not street or hn is None:
            continue
        # the flats of one entrance share its point and number
        key = (street, r['number'].strip(), r['postcode'].strip(), r['x'], r['y'])
        if key in seen:
            continue
        seen.add(key)
        lon, lat = utm_to_lonlat(float(r['x']), float(r['y']))
        yield ['%s %s %s' % (r['postcode'].strip(), street, r['number'].strip()), '', street, '', hn[0], '', hn[1], '',
               r['postcode'].strip(), r['city'].strip().upper(), '', '%.7f' % lat, '%.7f' % lon]


READERS = {'kartverket': (kartverket, ';'), 'dar': (dar, ',')}


def convert(kind, src, out):
    """Write OUT from the register download; returns the rows written."""
    reader, delim = READERS[kind]
    n = 0
    with open_csv(src) as f, open(out + '.partial', 'w', encoding='utf-8', newline='') as g:
        w = csv.writer(g)
        w.writerow(COLUMNS)
        for row in reader(csv.DictReader(f, delimiter=delim)):
            w.writerow(row)
            n += 1
    os.replace(out + '.partial', out)
    return n


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3 or argv[0] not in READERS:
        raise SystemExit(__doc__)
    print('%s: %d addresses' % (argv[2], convert(*argv)))


if __name__ == '__main__':
    main()
