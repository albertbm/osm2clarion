#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Facilities of an OSM extract as JSON, for bg_tiles.py --pois and poi_point.py.

Four genres of the unit's search list, with the ICODE codes the factory card uses
: restaurant 6 with a cuisine sub-code, hotel 5 with a chain
sub-code, hospital 11 and rest area 30 without one. A way or relation takes its centroid.
Needs osmium and shapely.

    extract_pois.py iceland-latest.osm.pbf pois.json [--rest-area-name ÁNINGARSTAÐUR] [--genres eu2011|na2014]
                    [--fuel-brands JSON] [--relations ID,ID] [-v]

--genres eu2011 adds petrol stations (with the brand sub-list), supermarkets, shopping centres,
pharmacies, banks, cash machines, post offices, police, cinemas, theatres, museums, pubs, and
railway and bus stations, under the codes of the 2011 European QY7 card. The 2017 QY8 card's
genre list has every one of these codes with the same meaning.
--genres na2014 files everything under the list of the 2014 North American QY8 card instead.
--fuel-brands '{"N1": 444}' files petrol stations under these chains instead of the card's own
({name: sub-category}); accents and case do not count, and the rest go under 400 OTHERS.

A facility without a name is dropped, since a POINT record needs one; --rest-area-name
gives unnamed rest areas that word (plus the road ref when tagged) instead. A node and an
area of one category within 50 m whose names match are one facility (dedupe); -v lists
every pair dropped. With --relations only facilities inside those boundary relations are kept:
a country's extract reaches past its border, and a place over it belongs to the neighbour's file.
"""
import json
import math
import sys
import unicodedata

RESTAURANT, HOTEL, HOSPITAL, REST_AREA = 6, 5, 11, 30
NO_SUB = 0xffff
CUISINE_OTHER, FAST_FOOD, CHAIN_OTHERS = 924, 906, 3500

# OSM cuisine= -> RESTAURANT sub-list code (REFER001/ICODE001.DAT, English list); the rest is 924 OTHER
CUISINES = {
    'african': 901, 'moroccan': 901, 'ethiopian': 901,
    'american': 902, 'grill': 902, 'steak_house': 902, 'steak': 902, 'bbq': 902, 'barbecue': 902,
    'austrian': 903,
    'chinese': 905,
    'burger': 906, 'sandwich': 906, 'hot_dog': 906, 'chicken': 906, 'kebab': 906, 'fish_and_chips': 906,
    'french': 907,
    'german': 908, 'bavarian': 908,
    'greek': 909,
    'italian': 910, 'pizza': 910,
    'japanese': 911, 'sushi': 911, 'ramen': 911,
    'indian': 912, 'nepalese': 912, 'pakistani': 912,
    'international': 913,
    'mexican': 914, 'tex-mex': 914, 'latin_american': 914, 'brazilian': 914, 'peruvian': 914, 'argentinian': 914,
    'seafood': 915, 'fish': 915,
    'spanish': 916, 'tapas': 916,
    'swiss': 917,
    'turkish': 918,
    'vegetarian': 919, 'vegan': 919,
    'vietnamese': 920, 'thai': 920,
    'asian': 921, 'korean': 921, 'indonesian': 921, 'malaysian': 921, 'filipino': 921,
    'polish': 922, 'hungarian': 922, 'czech': 922, 'balkan': 922, 'ukrainian': 922,
    'russian': 938,
}

# OSM brand= (folded to upper case) -> HOTEL sub-list code; anything else is 3500 OTHERS
CHAINS = {
    'BEST WESTERN': 3501, 'AC': 3502, 'COURTYARD': 3504, 'CROWNE PLAZA': 3505, 'HILTON': 3511,
    'HOLIDAY INN': 3512, 'INTERCONTINENTAL': 3515, 'B&B': 3516, 'B & B': 3516, 'MARRIOTT': 3517,
    'QUALITY INN': 3519, 'RADISSON': 3520, 'RADISSON BLU': 3520, 'RAMADA': 3521, 'CARLTON': 3524,
    'SHERATON': 3526, 'TRAVELODGE': 3528, 'COMFORT INN': 3537, 'IBIS': 3550, 'MERCURE': 3570,
    'NOVOTEL': 3578, 'PREMIER INN': 3583, 'SCANDIC': 3597, 'SOFITEL': 3601, 'CLARION HOTEL': 3620,
    'HYATT': 3619, 'PARK INN': 3625, 'PARK PLAZA': 3628, 'FIRST HOTELS': 3540, 'FIRST HOTEL': 3540,
}


# --genres eu2011: more genres, with the codes the 2011 European QY7 card (QSD-309-101) uses in
# its own POINT files (read from the factory Poland file: the names under each code tell the genre).
FUEL, FUEL_OTHER = 2, 400
FUEL_BRANDS = {'BP': 403, 'AUCHAN': 408, 'SHELL': 414, 'CARREFOUR': 417, 'TOTAL': 420, 'TOTALENERGIES': 420,
               'E.LECLERC': 426, 'E. LECLERC': 426, 'OMV': 432, 'INTERMARCHE': 446, 'INTERMARCHÉ': 446,
               'LOTOS': 449, 'NESTE': 454, 'ORLEN': 459, 'PKN ORLEN': 459, 'SLOVNAFT': 469, 'STATOIL': 471,
               'TESCO': 475,
               # the brands the 2014 card's Finnish, Swedish, Norwegian and Danish files list
               'ESSO': 407, 'GULF': 410, 'Q8': 427, 'OK': 457, 'OKQ8': 458, 'PREEM': 463, 'TEBOIL': 474, 'UNO-X': 479}
EU2011_AMENITY = {'bank': 14, 'atm': 34, 'pharmacy': 72, 'post_office': 71, 'police': 12, 'cinema': 47,
                  'theatre': 9, 'pub': 69, 'bar': 69, 'bus_station': 26}
EU2011_SHOP = {'supermarket': 35, 'mall': 20}
EU2011_NAMED_BY_BRAND = {FUEL, 14, 34, 35, 72, 71}     # a chain's outlet with no name= goes by its brand


_fuel = None       # --fuel-brands, by folded name


def fold(s):
    s = unicodedata.normalize('NFD', s or '')
    return ' '.join(''.join(c for c in s if not unicodedata.combining(c)).upper().split())


def set_fuel_brands(brands):
    """File petrol stations under brands {name: sub-category}; None: under the card's own."""
    global _fuel
    _fuel = {fold(n): c for n, c in brands.items()} if brands else None


def fuel_brand(tags, brands):
    """The sub-category of a petrol station's chain. A brand= settles it. Without one the name
    comes before the operator: Olís runs the ÓB stations."""
    for key in ('brand', 'name', 'operator'):
        v = fold(tags.get(key))
        got = next((c for n, c in brands.items() if v == n or v.startswith(n + ' ')), None)
        if got is not None or (v and key == 'brand'):
            return got or FUEL_OTHER
    return FUEL_OTHER


def classify_eu2011(tags):
    """(category, sub-category) under the wider genre list, or None."""
    a = tags.get('amenity')
    if a == 'fuel' and _fuel:
        return FUEL, fuel_brand(tags, _fuel)
    if a == 'fuel':
        b = (tags.get('brand') or tags.get('operator') or tags.get('name') or '').upper().strip()
        return FUEL, FUEL_BRANDS.get(b) or next((c for n, c in FUEL_BRANDS.items() if b.startswith(n + ' ')), FUEL_OTHER)
    if a in EU2011_AMENITY:
        return EU2011_AMENITY[a], NO_SUB
    if tags.get('shop') in EU2011_SHOP:
        return EU2011_SHOP[tags['shop']], NO_SUB
    if tags.get('tourism') == 'museum':
        return 8, NO_SUB
    if tags.get('railway') == 'station' and tags.get('station') not in ('subway', 'light_rail'):
        return 24, NO_SUB
    return None


# --genres na2014: the list of the 2014 North American QY8 card (GNAMX-20), read from its ICODE001.DAT.
# A set of its own: several European sub-codes mean another chain there (3516 is LA QUINTA INN).
NA_CUISINES = dict({k: v for k, v in CUISINES.items() if v not in (903, 916, 917, 918, 922)},
                   hawaiian=954, polynesian=954, korean=935, thai=926, vietnamese=920, filipino=952,
                   coffee_shop=944, bubble_tea=944, tea=944, sandwich=968, deli=968, bbq=928, barbecue=928,
                   steak_house=940, steak=940, grill=933, cajun=932, caribbean=932, middle_eastern=936,
                   lebanese=936, portuguese=960, vegetarian=919, vegan=919, indonesian=956, malaysian=956,
                   spanish=916, turkish=918)
NA_CHAINS = {'BEST WESTERN': 3501, 'COURTYARD': 3504, 'CROWNE PLAZA': 3505, 'DAYS INN': 3506, 'EMBASSY SUITES': 3508,
             'FAIRFIELD': 3509, 'HAMPTON INN': 3510, 'HILTON GARDEN INN': 3624, 'HILTON': 3511,
             'HOLIDAY INN EXPRESS': 3547, 'HOLIDAY INN': 3512, 'HYATT': 3619, 'INTERCONTINENTAL': 3515,
             'LA QUINTA': 3516, 'MARRIOTT': 3517, 'MOTEL 6': 3518, 'QUALITY INN': 3519, 'RADISSON': 3520,
             'RAMADA': 3521, 'RESIDENCE INN': 3523, 'RITZ-CARLTON': 3524, 'RITZ CARLTON': 3524, 'SHERATON': 3526,
             'SUPER 8': 3527, 'TRAVELODGE': 3528, 'COMFORT INN': 3537, 'FOUR SEASONS': 3544, 'RENAISSANCE': 3560,
             'W HOTELS': 3572, 'DOUBLETREE': 3622, 'ST. REGIS': 3665, 'ST REGIS': 3665}
NA_FUEL = {'ARCO': 402, 'BP': 403, 'CHEVRON': 404, 'CITGO': 405, 'CONOCO': 406, 'EXXON': 408, 'GULF': 410,
           'MOBIL': 411, 'PHILLIPS 66': 413, 'SHELL': 414, 'SINCLAIR': 415, 'SPEEDWAY': 416, 'SUNOCO': 417,
           'TEXACO': 419, 'MARATHON': 440, 'VALERO': 442, '76': 445, 'UNION 76': 445}
NA_STORES = {'7-ELEVEN': 801, 'AMPM': 802, 'CIRCLE K': 804}
NA_STORE_OTHER = 800
NA_AMENITY = {'bank': 14, 'atm': 34, 'post_office': 71, 'police': 12, 'cinema': 9, 'theatre': 9, 'pub': 49, 'bar': 49,
              'nightclub': 49, 'bus_station': 26, 'library': 36, 'fire_station': 92, 'school': 51, 'university': 22,
              'college': 22, 'car_rental': 3, 'car_wash': 85, 'hospital': HOSPITAL, 'ferry_terminal': 15}
NA_SHOP = {'supermarket': 35, 'mall': 110, 'department_store': 20}
NA_TOURISM = {'museum': 8, 'attraction': 21, 'zoo': 118}
NA_NAMED_BY_BRAND = {FUEL, 14, 34, 35, 68, 71}
NA_KEYS = ('amenity', 'tourism', 'healthcare', 'highway', 'railway', 'shop', 'aeroway')


def brand_code(tags, brands, other):
    b = fold(tags.get('brand') or tags.get('operator') or tags.get('name'))
    return next((c for n, c in brands.items() if b == n or b.startswith(n + ' ')), other)


def classify_na2014(tags):
    """(category, sub-category) under the North American list, or None."""
    a, t = tags.get('amenity'), tags.get('tourism')
    if a in ('restaurant', 'fast_food', 'cafe'):
        code = next((NA_CUISINES[c.strip()] for c in (tags.get('cuisine') or '').lower().replace(',', ';').split(';')
                     if c.strip() in NA_CUISINES), None)
        return RESTAURANT, code or {'fast_food': FAST_FOOD, 'cafe': 944}.get(a, CUISINE_OTHER)
    if t in ('hotel', 'guest_house', 'hostel', 'motel'):
        return HOTEL, brand_code(tags, NA_CHAINS, CHAIN_OTHERS)
    if a == 'fuel':
        return FUEL, brand_code(tags, NA_FUEL, FUEL_OTHER)
    if a == 'pharmacy' or tags.get('shop') in ('convenience', 'chemist'):
        return 68, brand_code(tags, NA_STORES, NA_STORE_OTHER)
    if a in NA_AMENITY:
        return NA_AMENITY[a], NO_SUB
    if tags.get('healthcare') == 'hospital':
        return HOSPITAL, NO_SUB
    if tags.get('shop') in NA_SHOP:
        return NA_SHOP[tags['shop']], NO_SUB
    if t in NA_TOURISM:
        return NA_TOURISM[t], NO_SUB
    if tags.get('highway') in ('rest_area', 'services'):
        return REST_AREA, NO_SUB
    if tags.get('railway') == 'station' and tags.get('station') not in ('subway', 'light_rail'):
        return 38, NO_SUB
    if tags.get('aeroway') == 'aerodrome' and tags.get('iata'):
        return 25, NO_SUB
    return None


GENRES = {'eu2011': classify_eu2011, 'na2014': classify_na2014}
WHOLE = {'na2014': (NA_KEYS, NA_NAMED_BY_BRAND)}      # sets that replace the base list: (keys read, named by brand)
# every key classify_base() and classify_eu2011() can say yes on: an object with none of them is
# never a facility, so the reader leaves it out before Python sees it (None: no filter)
KEYS = ('amenity', 'tourism', 'healthcare', 'highway', 'railway', 'shop')
_more = None
_whole = None


def classify(tags):
    """(category, sub-category) of a tagged object, or None."""
    if _whole:
        return _more(tags) if _more else None
    return classify_base(tags) or (_more(tags) if _more else None)


def place_name(tags, cat, wider):
    """The name a place is listed under, or None. wider: --genres is on."""
    by_brand = _whole[1] if _whole else EU2011_NAMED_BY_BRAND
    return tags.get('name') or (tags.get('brand') or tags.get('operator') if wider and cat in by_brand else None)


def classify_base(tags):
    a, t = tags.get('amenity'), tags.get('tourism')
    if a == 'restaurant' or a == 'cafe':
        return RESTAURANT, cuisine_code(tags.get('cuisine'))
    if a == 'fast_food':
        return RESTAURANT, FAST_FOOD
    if t in ('hotel', 'guest_house', 'hostel', 'motel'):
        return HOTEL, chain_code(tags.get('brand'))
    if a == 'hospital' or tags.get('healthcare') == 'hospital':
        return HOSPITAL, NO_SUB
    if tags.get('highway') in ('rest_area', 'services'):
        return REST_AREA, NO_SUB
    return None


def cuisine_code(cuisine):
    for c in (cuisine or '').lower().replace(',', ';').split(';'):
        if c.strip() in CUISINES:
            return CUISINES[c.strip()]
    return CUISINE_OTHER


def chain_code(brand):
    b = (brand or '').upper().strip()
    return CHAINS.get(b) or next((code for name, code in CHAINS.items() if b.startswith(name + ' ')), CHAIN_OTHERS)


def phone_text(phone):
    """The first number of a phone tag, if it is plain ASCII digits, spaces and + - ( )."""
    p = (phone or '').split(';')[0].strip()
    return p if p and len(p) <= 24 and all(c in '0123456789 +-()' for c in p) else None


DUP_M = 50     # two objects of one category this close with matching names are one facility
CLEAN = {'\u2018': "'", '\u2019': "'", '\u00b4': "'", '`': "'", '\u201c': '"', '\u201d': '"', '\u00d7': 'x',
         '\xa0': ' ', '\u2013': '-', '\u2014': '-', '\u200b': '', '\u00b1': ' '}   # typographic characters the keyboard cannot reach


def clean_name(name: str):
    return ' '.join(''.join(CLEAN.get(c, c) for c in name).split())


def same_site(a, b):
    """Same category, within DUP_M, and the same name or one name inside the other."""
    if a['cat'] != b['cat']:
        return False
    dy = (a['lat'] - b['lat']) * 111195
    dx = (a['lon'] - b['lon']) * 111195 * math.cos(math.radians(a['lat']))
    if dx * dx + dy * dy > DUP_M * DUP_M:
        return False
    x, y = a['name'].casefold(), b['name'].casefold()
    return x in y or y in x


def dedupe(pois):
    """(kept, dropped): OSM maps many facilities twice, as a node and as the building or
    grounds around it, sometimes under a longer name. The node wins over an area centroid,
    an earlier object over a later one."""
    rank = {'n': 0, 'w': 1, 'r': 2}
    cells = {}
    kept, dropped = [], []
    for p in sorted(pois, key=lambda p: (rank[p['id'][0]], p['id'])):
        cy, cx = int(p['lat'] * 1000), int(p['lon'] * 1000)
        near = (q for dy in (-1, 0, 1) for dx in (-1, 0, 1) for q in cells.get((cy + dy, cx + dx), ()))
        twin = next((q for q in near if same_site(p, q)), None)
        if twin is None:
            kept.append(p)
            cells.setdefault((cy, cx), []).append(p)
        else:
            dropped.append((p, twin))
    return kept, dropped


def main(argv):
    import osmium
    import osmium.filter
    import osmium.geom
    from shapely import wkb
    verbose = '-v' in argv
    if verbose:
        argv.remove('-v')
    rest_name = None
    if '--rest-area-name' in argv:
        i = argv.index('--rest-area-name')
        rest_name = argv[i + 1]
        del argv[i:i + 2]
    if '--genres' in argv:
        global _more, _whole
        i = argv.index('--genres')
        if argv[i + 1] not in GENRES:
            raise SystemExit('--genres %s: one of %s' % (argv[i + 1], ', '.join(GENRES)))
        _more = GENRES[argv[i + 1]]
        _whole = WHOLE.get(argv[i + 1])
        del argv[i:i + 2]
    if '--fuel-brands' in argv:
        i = argv.index('--fuel-brands')
        set_fuel_brands(json.loads(argv[i + 1]))
        del argv[i:i + 2]
    import shapely
    region = None
    if '--relations' in argv:
        import osm_roads
        i = argv.index('--relations')
        region = osm_roads.region(argv[0], {int(v) for v in argv[i + 1].split(',')})
        shapely.prepare(region)
        del argv[i:i + 2]
    src, dest = argv
    fab = osmium.geom.WKBFactory()
    out, dropped = [], {}
    outside = 0

    def take(kind, oid, tags, lon, lat):
        nonlocal outside
        cs = classify(tags)
        if cs is None:
            return
        if region is not None and not shapely.intersects_xy(region, lon, lat):
            outside += 1
            return
        name = place_name(tags, cs[0], _more is not None)
        if not name:
            if cs[0] == REST_AREA and rest_name:
                name = rest_name + (' ' + tags['ref'] if tags.get('ref') else '')
            else:
                dropped[cs[0]] = dropped.get(cs[0], 0) + 1
                return
        poi = dict(id='%s%d' % (kind, oid), name=clean_name(name), cat=cs[0], sub=cs[1],
                   lat=round(lat, 7), lon=round(lon, 7))
        phone = phone_text(tags.get('phone') or tags.get('contact:phone'))
        if phone:
            poi['phone'] = phone
        out.append(poi)

    class H(osmium.SimpleHandler):
        def node(self, n):
            if n.location.valid():
                take('n', n.id, {t.k: t.v for t in n.tags}, n.location.lon, n.location.lat)

        def area(self, a):
            tags = {t.k: t.v for t in a.tags}
            if classify(tags) is None:
                return
            try:
                g = wkb.loads(bytes.fromhex(fab.create_multipolygon(a)))
            except (RuntimeError, osmium.InvalidLocationError):
                return
            c = g.centroid
            take('w' if a.from_way() else 'r', a.orig_id(), tags, c.x, c.y)

    # only objects with a key classify() reads reach Python: a country has 200 million bare nodes
    keys = _whole[0] if _whole else KEYS
    H().apply_file(src, locations=True, filters=[osmium.filter.KeyFilter(*keys)] if keys else [])
    out, twins = dedupe(out)
    out.sort(key=lambda p: (p['cat'], p['lat'], p['lon'], p['id']))
    with open(dest, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    per = {}
    for p in out:
        per[p['cat']] = per.get(p['cat'], 0) + 1
    print('pois %d: %s; unnamed dropped %s; same-site twins dropped %d'
          % (len(out), ' '.join('cat %d: %d' % kv for kv in sorted(per.items())),
             ' '.join('cat %d: %d' % kv for kv in sorted(dropped.items())) or 'none', len(twins)))
    if region is not None:
        print('outside the relations: %d' % outside)
    for p, q in twins if verbose else twins[:20]:
        print('  %s %r -> %s %r' % (p['id'], p['name'], q['id'], q['name']))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
