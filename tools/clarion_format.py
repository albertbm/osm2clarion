# SPDX-License-Identifier: GPL-3.0-or-later
"""The two map formats the tools write, and the values that differ between them.

X08-03-00 is the ZENRIN database on QY8 units, X08-02-00 the HITACHI one on QY7 units.
The container, grid and record layouts are shared. What differs is measured on the 2014
QY7 card (QSD-357-101) against the 2014 and 2017 QY8 European cards: a few header strings
and constants, the fill around the level and box tables, the length of the section table,
the section 2 level types, the zlib window and padding of a record, and how a directory
stores its mesh x, Latin-1 labels against UTF-8, and word 19 of a level-1 road-shape record
(0 on all 10,508 of B60R048R's, 0x8104 on QY8). A section 2 record's class-group table
counts a node under its class in both, but a link end under its node's class in QY8 (983 of
983 on B68R058R) and under its link's class in QY7 (3,001 of 3,001 on B60R048R and B58R050R).
A QY7 section 2 level 2 record is QY8's two parts, each its own zlib record in pairs 2c and
2c+1 of a 512-byte slot (all 61 columns on B68R058R).

The road-shape record differs in more places, all measured on B58R050R of the QY7 card:
words 3 and 5 of a level-1 link string lack the QY8 constants (177,782 of 177,782 strings
have no low nibble in word 3 and 0 in word 5); a two-way link sets bit 13 of its style word
where QY8 sets bit 12 (18,593 two-way against 1,399 one-way starts), a ferry included; a
record with no restricted link has no tail table, where QY8 writes one of plain runs (1,518
records without, none with runs alone); and the names item ends in three area
codes at both levels, where the QY8 build writes its own constants. A road label's entry
has flags 0x2800 (28,505 of 28,505 on B58R050R) against 0x2000 on QY8.

In the coarse file a level-3 road shape has bit 15 beside its point count, as levels 4 and
5 have on both cards (200,001 of 200,001 shapes sampled; never on the QY8 file), and a
level-5 names section has no sub-table. An unnamed coarse shape is written plain on QY7:
word 3 there is the ring code again (0, 1, 3 or 7 on the card) and the y bits follow the
one-way sense, neither of which the coarse builder knows, and 0 is a value the card has.

The coarse graph at levels 4 and 5 has the level-2 form: part A and part B are two zlib
records in the pairs 2c and 2c + 1, in a directory of type 0x91 (385 and 34 columns on the
card, every part of which parses and re-encodes with the QY8 codec). The selector in part
B's second word rotates as on QY8 but one step further on (385 of 385 and 34 of 34).

Two rules found on the QY7 card hold on QY8 too and are written for both. The first word of
a level-1 unit counts the parcel's nodes with three or more links (3,000 of 3,000 records on
B58R050R and on B60R048R, 983 of 983 on the QY8 tile B68R058R). A level-2 string carries in
word 3 the 3-bit code its links have in the graph's word 4, 7 for a roundabout (706 strings
on B58R050R; on the QY8 tiles B68R058R and B48R060R the code is always one its links carry).

A background layer of polygons or lines opens a subgroup per shape type on QY8 (no subgroup
holds two types in 9.8 million groups on three European cards) and is one subgroup with the
types mixed on QY7 (2,932 of 52,292 layer-3 groups at level 1 on four tiles mix them).

A tile names its own format in its FORMAT VERSION string, so a reader takes it from the
header; a writer takes it from the profile's `format`.
"""
import os
import zlib

FORMAT_OFF = 0xa0

# Spellings of letters outside Latin-1 in the factory's QY7 names, matched against the 2017
# QY8 card's UTF-8 names for the same places: Ő -> Ô 6,310 times and Ű -> Û 748 (Hungary;
# O 3, U 0), Ł -> L in 15,037 Polish names (dropped 97). No factory name has Œ on either
# card; they spell the words with OE (COEUR 336, BOEUF 136, SOEUR 42 in France).
# Read from the street names of the 2011 QY7 card (QSD-309-101) alone: Đ -> DJ in Croatia
# (TUDJMAN 112, DJURE 76, RUDJER 71, DJAKOV 29 against TUDMAN 1, RUDER 1), and no name of
# its 33 countries has ß: Germany spells 671,793 names with SS (STRASSE).
NAME_FOLD = {'Œ': 'OE', 'œ': 'oe', 'Ő': 'Ô', 'ő': 'ô', 'Ű': 'Û', 'ű': 'û', 'Ł': 'L', 'ł': 'l',
             'Đ': 'DJ', 'đ': 'dj', 'ẞ': 'SS'}


# Extra letters without a factory spelling or a decomposable accent take the letters
# of PLAIN when a profile enables [build] plain_letters. NAME_FOLD always applies.
# O2C_PLAIN_LETTERS passes the option to tools that read a format from a file.
PLAIN_ENV = 'O2C_PLAIN_LETTERS'
PLAIN_LETTERS = os.environ.get(PLAIN_ENV) == '1'


def plain_letters(on):
    global PLAIN_LETTERS
    PLAIN_LETTERS = bool(on)
    if on:
        os.environ[PLAIN_ENV] = '1'
    else:
        os.environ.pop(PLAIN_ENV, None)


# Dashes and quotes Latin-1 lacks, as the ASCII sign the stock names have in their place
# (FRIEDRICH-ENGELS-RING, KAARLE IX'N KATU). Always applied: unfolded they are a '?'.
SIGN_FOLD = {'\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-', '\u2212': '-',
             '\u2018': "'", '\u2019': "'", '\u201a': "'", '\u02bc': "'", '\u201c': '"', '\u201d': '"', '\u201e': '"'}


PLAIN = {'Ħ': 'H', 'ħ': 'h', 'ı': 'i', 'Ŧ': 'T', 'ŧ': 't',
         'Ŋ': 'N', 'ŋ': 'n', 'ĸ': 'k', 'Ŀ': 'L', 'ŀ': 'l'}


# Map-label letters drawn from the unit's own map font. The QY7 map font (FDL
# dig_pfont_ucs_iso88591_hei_wx in ROM A) carries Latin Extended-A, but a QY7 tile spells
# names in Latin-1 bytes. `[build] map_letters = "pl"` writes map labels with a language's
# letters in the bytes of Latin-1 symbols no name uses (slots), and the build's `font` step
# (map_font.py) copies those letters' glyphs into the symbols' places in the card's font.
# A set is one language's capitals outside Latin-1: a glyph must fit the room of the symbol
# it replaces, and the rooms hold one such set, not all of them. Each table was fitted to
# the font of the 2011 EU card (QSD-309-101); map_font.py checks the fit on the card it
# patches. Labels are capitals on this unit, so a small letter takes its capital's slot.
# O2C_MAP_LETTERS passes the option to tools that read a format from a file.
MAP_LETTERS_ENV = 'O2C_MAP_LETTERS'
MAP_SLOTS = {
    'pl': {'Ł': '\xa3', 'Ą': '\xa4', 'Ć': '\xa2', 'Ś': '\xbc', 'Ę': '\xa9', 'Ń': '\xa5', 'Ź': '\xb1', 'Ż': '\xb3'},
    'cs': {'Č': '\xbc', 'Ď': '\xb3', 'Ě': '\xa5', 'Ň': '\xa2', 'Ř': '\xbd', 'Š': '\xae', 'Ť': '\xb5', 'Ů': '\xa7', 'Ž': '\xa3'},
    'sk': {'Č': '\xbc', 'Ď': '\xb3', 'Ľ': '\xb8', 'Ĺ': '\xb1', 'Ň': '\xbd', 'Ŕ': '\xa3', 'Š': '\xae', 'Ť': '\xb5', 'Ž': '\xa5'},
    'hu': {'Ő': '\xbd', 'Ű': '\xa3'},
    'hr': {'Č': '\xbc', 'Ć': '\xa3', 'Đ': '\xa5', 'Š': '\xae', 'Ž': '\xb3'},      # also Slovenian, Bosnian, Serbian in Latin letters
    'ro': {'Ă': '\xa3', 'Ş': '\xa4', 'Ţ': '\xb3'},
    'lv': {'Ā': '\xa3', 'Č': '\xbc', 'Ē': '\xb5', 'Ģ': '\xa2', 'Ī': '\xb9', 'Ķ': '\xb3', 'Ļ': '\xb8', 'Ņ': '\xbd', 'Š': '\xae',
           'Ū': '\xa5', 'Ž': '\xa7'},
    'lt': {'Ą': '\xb3', 'Č': '\xbc', 'Ę': '\xbd', 'Ė': '\xb5', 'Į': '\xb1', 'Š': '\xae', 'Ų': '\xa3', 'Ū': '\xa5', 'Ž': '\xa2'},
    'et': {'Š': '\xae', 'Ž': '\xa5'},
    'mt': {'Ċ': '\xbd', 'Ġ': '\xbc', 'Ħ': '\xa3', 'Ż': '\xb5'},
    'se': {'Č': '\xbc', 'Đ': '\xa5', 'Ŋ': '\xa3', 'Š': '\xae', 'Ŧ': '\xb1', 'Ž': '\xb3'},      # Northern Sami (Á is Latin-1)
}
# A letter the font lacks takes the glyph, and so the slot, of the one drawn most like it:
# Romanian's comma-below letters those with a cedilla.
MAP_GLYPH = {'Ș': 'Ş', 'Ț': 'Ţ'}
for _set in MAP_SLOTS.values():
    _set.update({c: _set[g] for c, g in MAP_GLYPH.items() if g in _set})
MAP_LETTERS = MAP_SLOTS.get(os.environ.get(MAP_LETTERS_ENV, ''), {})


def map_glyphs(name):
    """{slot code point: code point of the glyph it takes} of a set: what the font step writes."""
    return {ord(slot): ord(c) for c, slot in MAP_SLOTS[name].items() if c not in MAP_GLYPH}


def map_letters(name):
    """Turn the map-label slots of the set `name` ('pl', 'cs', ...) on, or off for '' / None / False."""
    global MAP_LETTERS
    if name and name not in MAP_SLOTS:
        raise ValueError('map_letters: unknown set %r (known: %s)' % (name, ', '.join(MAP_SLOTS)))
    MAP_LETTERS = MAP_SLOTS.get(name or '', {})
    if MAP_LETTERS:
        os.environ[MAP_LETTERS_ENV] = name
    else:
        os.environ.pop(MAP_LETTERS_ENV, None)


# [build] list_letters = true: names in the address, crossing and POI lists (ADDRE, INTER,
# POINT, ICODE/ICADM, EV, FRWAY) take the same slots, through Format.text. The unit draws
# those lists with the same font; their search keys stay ASCII (addre_io.fold_key reads a
# slot back as its plain letter, unslot_key).
LIST_LETTERS_ENV = 'O2C_LIST_LETTERS'
LIST_LETTERS = os.environ.get(LIST_LETTERS_ENV) == '1'


def list_letters(on):
    """Turn slot letters in list names on (needs a map_letters set) or off."""
    global LIST_LETTERS
    if on and not MAP_LETTERS:
        raise ValueError('list_letters needs [build] map_letters')
    LIST_LETTERS = bool(on)
    if LIST_LETTERS:
        os.environ[LIST_LETTERS_ENV] = '1'
    else:
        os.environ.pop(LIST_LETTERS_ENV, None)


def unslot_key(s):
    """A stored name with each slot read back as its plain letter (\xa3 -> L): the key the
    keyboard types. Unchanged unless list_letters is on: without it no list name holds a slot,
    and a symbol there (®, §, ½) is the symbol."""
    if not (MAP_LETTERS and LIST_LETTERS):
        return s
    import unicodedata
    back = {v: PLAIN.get(k) or NAME_FOLD.get(k) or unicodedata.normalize('NFKD', k)[0]
            for k, v in MAP_LETTERS.items() if k not in MAP_GLYPH}
    return ''.join(back.get(c) or c for c in s)


def list_text(s):
    """A list name with the slots of list_letters (text before Latin-1 encoding)."""
    return slot_letters(s) if LIST_LETTERS else s


def slot_letters(s):
    """A map label with its letters moved to the font slots of map_letters, in upper case
    as the map font has them; unchanged when no set is on."""
    if not MAP_LETTERS:
        return s
    import unicodedata
    return ''.join(MAP_LETTERS.get(c.upper(), c) for c in unicodedata.normalize('NFC', s))


def unslot(s):
    """A map label as read off the card (decoded Latin-1) with each font slot of map_letters
    back to what text() writes for its letter: the inverse of slot_letters for the readers that
    hold a label against text() names (address and crossing matching, card checks). Unchanged
    when no set is on."""
    if not MAP_LETTERS:
        return s
    back = {v: X08_02.text(k).decode(X08_02.codec) for k, v in MAP_LETTERS.items() if k not in MAP_GLYPH}
    return ''.join(back.get(c) or c for c in s)


class Format:
    def __init__(self, name, unit, ident, consts, zero, table_fill, sect_slots, levels, zmagic, wbits, pad, x_base,
                 codec, shape_w19, ends_by_link, shape_w3=0x0004, shape_w5=0x8004, twoway=0x1000,
                 ferry_style=0x001e, ferry_kmh=151.2, tail_runs=True, area_items=False, label_flags=0x2000, coarse_unnamed=(0x3000, 0x4000), l3_points=0,
                 level_count=True, refer_v5=False, style_every_link=False, colon_names=False, slip_code=0x3000,
                 class_flag=0x80, class_plain=10, reg_exit=0, oneway_end_words=True, pairing_by_child=False, next_across=False,
                 sign_sep='\x1f', sign_sorted=False, sign_bare=False, sec4_pad=2, lane_dist=0, lane_tail=(0x8000, 1), lane_one_exit=False,
                 bg_by_type=True, coarse_x_base=None, coarse_bg=None, ferries_land4=False, speed_bands=()):
        self.name, self.unit = name, unit
        self.ident = ident              # UTF-16BE strings by offset
        self.consts = consts            # raw hex by offset, outside the 0xff fill
        self.zero = zero                # (start, end) ranges written as zero
        self.table_fill = table_fill    # fill byte after the level and box tables
        self.sect_slots = sect_slots    # length of the section table at 0x800
        self.levels = levels            # section id -> [(level, type)], in factory order
        self.zmagic = zmagic            # the two bytes a compressed record starts with
        self.wbits = wbits
        self.pad = pad                  # a compressed record is zero-padded to this many bytes
        self.x_base = x_base            # directories and section tables store mesh x minus this
        self.codec = codec              # label text
        self.shape_w19 = shape_w19      # word 19 of a level-1 road-shape record
        self.ends_by_link = ends_by_link  # graph header counts a link end under its link's class, not its node's
        self.shape_w3 = shape_w3        # constant in word 3 of a level-1 link string
        self.shape_w5 = shape_w5        # word 5 of a level-1 link string
        self.twoway = twoway            # style word bit of a two-way link
        self.ferry_style = ferry_style  # style word of a ferry link
        self.ferry_kmh = ferry_kmh      # every ferry link's length over its time: 4.2 m a step on QY8, 25/6 m on QY7
        self.tail_runs = tail_runs      # a record with nothing restricted still has a tail of plain runs
        self.area_items = area_items    # a names item ends in the parcel's three area codes
        self.label_flags = label_flags  # flags word of a road label entry
        self.coarse_unnamed = coarse_unnamed  # word 3 and the y bits lev_roads gives an unnamed coarse shape
        self.l3_points = l3_points      # bit set beside the point count of a level-3 coarse shape
        self.level_count = level_count  # a link's w4 bits 1-2 and a level-2 node's flag count the levels above; else 1 for any
        self.refer_v5 = refer_v5        # REFER files in the V05 layout: see addre_io
        self.style_every_link = style_every_link  # a level-1 link header repeats an unchanged style word
        self.slip_code = slip_code      # link code of a one-way slip road, in shape word 3 and graph w4, the same on both (0 would leave it out)
        self.colon_names = colon_names  # a street file keeps a name's colon; else the label's apostrophe (KAARLE IX'N KATU)
        self.class_flag = class_flag    # bit 7 of a link class word's low byte
        self.class_plain = class_plain  # the first link class whose word lacks 0x10
        self.reg_exit = reg_exit        # bits 8-11 of a regulation word
        self.oneway_end_words = oneway_end_words  # a one-way link's arriving end bars every entry, its leaving end itself
        # a level-4 ferry ends on a level-4 road: no ferry-only part over the Nordic tiles of the 2014 QY7 card,
        # 877 of 1,136 ferry lines on no road on the QY8 card
        self.ferries_land4 = ferries_land4
        # the km/h a link's time is counted at: 96% and more of the road km of three 2014 QY7 tiles is at one of
        # these and none of it at 40, 80 or 110; empty where no stock card was measured
        self.speed_bands = speed_bands
        self.pairing_by_child = pairing_by_child  # coarse part B lists a child parcel's nodes by child index; level 2 does in both formats
        self.next_across = next_across  # a level-2 link triple may name the twin across a level-1 parcel line, with that parcel's cell
        self.sign_sep = sign_sep        # between the names of one field of a signpost text
        self.sign_sorted = sign_sorted  # a section-4 text block holds its texts in byte order; else in order of first use
        self.sign_bare = sign_bare      # a signpost reached over one link lists no approach
        self.sec4_pad = sec4_pad        # a section-4 record is zero-padded to this many bytes
        self.lane_dist = lane_dist      # word 8 of a lane entry
        self.lane_tail = lane_tail      # last word of a lane exit, and the zero words that end a lane list
        self.lane_one_exit = lane_one_exit  # a lane entry may have a single exit: none of 19,286 on QY8, 7,972 of 17,078 on QY7
        self.bg_by_type = bg_by_type    # a polygon or line layer opens a subgroup per shape type; else one with types mixed
        # per coarse level: what its directory's x is stored less, and the third word of its background records
        self.coarse_x_base = coarse_x_base or dict.fromkeys((3, 4, 5, 6), x_base)
        self.coarse_bg = coarse_bg or dict.fromkeys((3, 4, 5, 6), (0xfa,))

    def text(self, s, list_name=True):
        """Label bytes. A letter outside Latin-1 takes the factory's spelling (NAME_FOLD), or
        else loses its accent rather than the label. With list_letters a list name takes the
        font slots; list_name=False (signposts: not seen drawn with slots) leaves them out."""
        if LIST_LETTERS and list_name:
            s = slot_letters(s)
        try:
            return s.encode(self.codec)
        except UnicodeEncodeError:
            import unicodedata
            s = ''.join(NAME_FOLD.get(c) or SIGN_FOLD.get(c, c) for c in unicodedata.normalize('NFC', s))
            return ''.join(c if ord(c) < 256 else (PLAIN_LETTERS and PLAIN.get(c)) or unicodedata.normalize('NFKD', c)[0] for c in s).encode(self.codec, 'replace')

    def spellable(self, s):
        """s without the letters text() has only a '?' for: a script the codec lacks."""
        try:
            s.encode(self.codec)
            return s
        except UnicodeEncodeError:
            return ' '.join(''.join(c for c in s if c == '?' or self.text(c, False) != b'?').split())

    def label(self, s):
        """Map-label bytes: text() after the font slots of map_letters."""
        return self.text(slot_letters(s))

    def is_zlib(self, raw):
        return raw[:2] == self.zmagic

    def deflate(self, plain):
        """A compressed record as the factory writes it, padding included."""
        c = zlib.compressobj(6, zlib.DEFLATED, self.wbits, 8)
        z = c.compress(plain) + c.flush()
        return z + bytes(-len(z) % self.pad)

    def inflate(self, raw):
        """A record's plain bytes; an uncompressed record comes back as it is."""
        return zlib.decompress(raw) if self.is_zlib(raw) else raw

    def __repr__(self):
        return '<Format %s (%s)>' % (self.name, self.unit)


_SEC1 = [(6, 0x80), (5, 0x90), (4, 0x91), (3, 0x91), (2, 0x91), (1, 0x92)]
_SEC4 = [(1, 0x93)]

X08_03 = Format(
    'x08-03', 'QY8',
    ident={0x00: 'CLARION', 0x40: 'ZENRIN', 0x80: 'CLA-NAVI06-01',
           0xa0: 'FORMAT VERSION X08-03-00', 0x162: 'V06.00.00'},
    consts={0x160: '1600', 0x182: '24ff', 0x18c: '3f' * 20, 0x3ac: '0100',
            0x4ed: '01011000000120', 0x5cc: '80000000', 0x5d4: '0b0b'},
    zero=((0x4ac, 0x4ed), (0x52c, 0x5cc), (0x5d6, 0x800), (0x800 + 6 * 300, 0x1000)),
    table_fill=0xff, sect_slots=300,
    levels={1: _SEC1, 2: [(5, 0x81), (4, 0x81), (2, 0x81), (1, 0x90)], 4: _SEC4},
    zmagic=b'\x58\x85', wbits=13, pad=2, x_base=0, codec='utf-8', shape_w19=0x8104, ends_by_link=False,
    # the 2017 European card: level 3 dirs at x 904 to 968 and level 6 at 904, levels 4 and 5 at 65416;
    # 8,901 level-3 records with 0x19, 751 level-4 with 0x3e8, 121 level-5 with 0xfa (60) or 0xfa0 (61)
    coarse_x_base={3: 0, 4: 1024, 5: 1024, 6: 0},
    coarse_bg={3: (0x19,), 4: (0x3e8,), 5: (0xfa, 0xfa0), 6: (0xfa0,)})

# All 46 tile and LEV headers on the QY7 card rebuild from these.
X08_02 = Format(
    'x08-02', 'QY7',
    ident={0x00: 'CLARION', 0x40: 'HITACHI', 0x80: 'CLA-NAVI05-01',
           0xa0: 'FORMAT VERSION X08-02-00', 0x162: 'V05.00.00'},
    consts={0x160: '1600', 0x182: '24ff', 0x18c: '3f' * 20, 0x3ac: '0000',
            0x5cc: '80000000', 0x5d4: '0b0b'},
    zero=((0x4ac, 0x5cc), (0x5d6, 0x800), (0x800 + 6 * 341, 0x1000)),
    table_fill=0x00, sect_slots=341,
    levels={1: _SEC1, 2: [(5, 0x91), (4, 0x91), (2, 0x91), (1, 0x90)], 4: _SEC4},
    zmagic=b'\x78\x9c', wbits=15, pad=4, x_base=1024, codec='latin-1', shape_w19=0, ends_by_link=True,
    shape_w3=0, shape_w5=0, twoway=0x2000, ferry_style=0x201e, ferry_kmh=150, tail_runs=False, area_items=True, label_flags=0x2800, coarse_unnamed=(0, 0), l3_points=0x8000,
    level_count=False, refer_v5=True, style_every_link=True, colon_names=True,
    class_flag=0, class_plain=11, reg_exit=3, oneway_end_words=False, pairing_by_child=True, next_across=True,
    sign_sep=':', sign_sorted=True, sign_bare=True, sec4_pad=4, lane_dist=0x7f00, lane_tail=(0xbfe0, 2), lane_one_exit=True,
    bg_by_type=False, ferries_land4=True, speed_bands=(10, 30, 50, 70, 90, 100, 130, 160))

FORMATS = {f.name: f for f in (X08_03, X08_02)}
DEFAULT = X08_03


# The North American QY8 database is X08-03 with two other header values, the same on all 117 tiles
# and the coarse file of the 2014 card. O2C_MARKET passes the market to tools that take no profile.
MARKET_ENV = 'O2C_MARKET'
MARKET_CONSTS = {'usa': {0x182: '26ff', 0x5d4: '0f0f'}}
_EUR_CONSTS = dict(X08_03.consts)
MARKET = ''


def market(name):
    """Turn a market's header values on, or back to the European ones for '' / None."""
    global MARKET
    name = name or ''
    if name and name not in MARKET_CONSTS:
        raise ValueError('unknown market %r (known: %s)' % (name, ', '.join(MARKET_CONSTS)))
    MARKET = name
    X08_03.consts.clear()
    X08_03.consts.update(_EUR_CONSTS)
    X08_03.consts.update(MARKET_CONSTS.get(name, {}))
    if name:
        os.environ[MARKET_ENV] = name
    else:
        os.environ.pop(MARKET_ENV, None)


# The time zone of a level-1 road record. The low byte of words 5 and 19 is the offset from UTC in
# quarter hours, with 0x80 set west of Greenwich: 04 in Spain, 00 in Portugal, a8 in Hawaii.
# Daylight saving is 0x0004 in word 3 and 0x80 in a link's class word; Arizona's parcels have neither.
ZONE_ENV = 'O2C_ZONE'
_EUR_ZONE = (X08_03.shape_w3, X08_03.shape_w5, X08_03.shape_w19, X08_03.class_flag)
# {ISO 3166 numeric: (hours from UTC, daylight saving)}, as the stock European card has them.
# It has no roads under the codes after Turkey's. Turkey is +2 there and moved to +3 in 2016.
# The Canary Islands are Spain at 0 on the card: a profile for them sets [roads] utc_offset.
ZONES = {
    **dict.fromkeys((372, 620, 826), (0, True)),
    **dict.fromkeys((8, 20, 40, 56, 70, 191, 203, 208, 250, 276, 348, 380, 438, 442, 492, 499, 528, 578, 616,
                     674, 688, 703, 705, 724, 752, 756, 807), (1, True)),
    **dict.fromkeys((100, 233, 246, 300, 428, 440, 498, 642, 804), (2, True)),
    112: (3, False), 792: (3, False),
    352: (0, False), 234: (0, True), 831: (0, True), 832: (0, True), 833: (0, True), 292: (1, True), 336: (1, True),
    470: (1, True), 196: (2, True), 248: (2, True),
}
_zone_set = False      # a profile's own utc_offset holds for every road it writes


def zone_words(hours, daylight_saving):
    """(word 3 bits, word 5, word 19, class word bit) for an offset from UTC in hours."""
    q = round(abs(hours) * 4)
    if not 0 <= q < 0x80:
        raise ValueError('utc_offset %r is out of range' % hours)
    z = q | (0x80 if hours < 0 else 0)
    return (4 if daylight_saving else 0), 0x8000 | z, 0x8100 | z, (0x80 if daylight_saving else 0)


def zone(hours=None, daylight_saving=True):
    """Set the time zone words of X08-03 road records, or put the European ones back for None."""
    global _zone_set
    _zone_set = hours is not None
    if hours is None:
        words = _EUR_ZONE
        os.environ.pop(ZONE_ENV, None)
    else:
        words = zone_words(hours, daylight_saving)
        os.environ[ZONE_ENV] = '%s,%d' % (hours, bool(daylight_saving))
    X08_03.shape_w3, X08_03.shape_w5, X08_03.shape_w19, X08_03.class_flag = words


def road_zone(fmt, country):
    """(word 3 bits, word 5, class word bit) of a road in this country."""
    if fmt is not X08_03 or _zone_set or country not in ZONES:
        return fmt.shape_w3, fmt.shape_w5, fmt.class_flag
    w3, w5, _, flag = zone_words(*ZONES[country])
    return w3, w5, flag


def record_zone(fmt, countries):
    """Word 19 of a record: the westernmost zone of its countries, in whichever order it lists them."""
    if fmt is not X08_03 or _zone_set or not any(c in ZONES for c in countries):
        return fmt.shape_w19
    return zone_words(min(ZONES[c][0] for c in countries if c in ZONES), True)[2]


# what a parent build put in the environment: a profile that names neither goes back to these
ENV_MARKET, ENV_ZONE = os.environ.get(MARKET_ENV, ''), os.environ.get(ZONE_ENV, '')


def inherited_zone():
    if ENV_ZONE:
        hours, dst = ENV_ZONE.split(',')
        zone(float(hours), dst == '1')
    else:
        zone(None)


market(ENV_MARKET)
inherited_zone()


def get(name):
    if name not in FORMATS:
        raise SystemExit('unknown map format %r (known: %s)' % (name, ', '.join(FORMATS)))
    return FORMATS[name]


def of_header(h):
    """The format a tile header names. A header without a known FORMAT VERSION string,
    such as one built in a test, is read as X08-03."""
    s = bytes(h[FORMAT_OFF:FORMAT_OFF + 48])
    for f in FORMATS.values():
        if s == f.ident[FORMAT_OFF].encode('utf-16-be'):
            return f
    return DEFAULT


def slot_body(section, level_type):
    """Bytes per directory slot. Section 1 uses 512; so does an X08-02 section 2 level of
    type 0x91, which X08-03 types 0x81 and gives 256."""
    return 512 if section == 1 or level_type == 0x91 else 256
