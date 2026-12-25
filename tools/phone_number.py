# SPDX-License-Identifier: GPL-3.0-or-later
"""Phone numbers as the stock cards write them: +(354)-4443001."""

# ITU calling codes of one and of two digits; every other is three
CALLING_1 = '17'
CALLING_2 = frozenset('20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 '
                      '66 81 82 84 86 90 91 92 93 94 95 98'.split())


def phone_text(s, calling_code=None):
    """+48 22 123 45 67 as the factory writes one: +(48)-221234567; None when it is no number.
    Only ASCII digits count (str.isdigit takes full-width ones too), and the country code is
    as long as the ITU makes it: +1 212 555 0100 is +(1)-2125550100. A number without a country
    code gets calling_code (354), and is None when there is none to give it."""
    digits = ''.join(c for c in s if c in '0123456789')
    if not s.strip().lstrip('( ').startswith('+'):
        if calling_code is None:
            return None
        code, abroad = str(calling_code), digits.startswith('00')
        digits = digits.lstrip('0')
        # 354 444 3001 and 0354 444 3001 have the country code, 444 3001 has not
        if not abroad and not (digits.startswith(code) and len(digits) >= len(code) + 7):
            if len(digits) < 6:
                return None     # 112, 1717
            digits = code + digits
    if not 9 <= len(digits) <= 13:
        return None
    n = 1 if digits[0] in CALLING_1 else 2 if digits[:2] in CALLING_2 else 3
    return ('+(%s)-%s' % (digits[:n], digits[n:])).encode('ascii')
