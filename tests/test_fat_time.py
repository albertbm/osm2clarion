# SPDX-License-Identifier: GPL-3.0-or-later
"""fat_time() stamps every FAT write with the wall clock unless $SOURCE_DATE_EPOCH
pins it, which is how build.py makes two runs of the same recipe byte-identical."""
import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import fatwrite


class FatTime(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.pop('SOURCE_DATE_EPOCH', None)

    def tearDown(self):
        if self.old is None:
            os.environ.pop('SOURCE_DATE_EPOCH', None)
        else:
            os.environ['SOURCE_DATE_EPOCH'] = self.old

    def test_source_date_epoch_overrides_the_ts_argument(self):
        os.environ['SOURCE_DATE_EPOCH'] = '1000000000'  # 2001-09-09
        want = fatwrite.fat_time(1000000000.0)
        self.assertEqual(fatwrite.fat_time(1577836800.0), want)   # 2020-01-01, ignored
        self.assertEqual(fatwrite.fat_time(time.time()), want)

    def test_two_calls_without_the_variable_can_still_differ(self):
        # the pre-fix behaviour, kept working for a caller that wants a real timestamp
        os.environ.pop('SOURCE_DATE_EPOCH', None)
        self.assertEqual(fatwrite.fat_time(1577836800.0), fatwrite.fat_time(1577836800.0))
        self.assertNotEqual(fatwrite.fat_time(1577836800.0), fatwrite.fat_time(1577836800.0 + 86400))

    def test_every_field_sits_where_fat_puts_it(self):
        # 2021-03-04 05:06:08 UTC: no two fields are equal, so a swapped pair shows
        t, d = fatwrite.fat_time(1614834368.0)
        self.assertEqual(int.from_bytes(t, 'little'), 5 << 11 | 6 << 5 | 8 // 2)
        self.assertEqual(int.from_bytes(d, 'little'), (2021 - 1980) << 9 | 3 << 5 | 4)

    def test_the_time_zone_does_not_matter(self):
        os.environ['SOURCE_DATE_EPOCH'] = '946684800'      # 2000-01-01 00:00 UTC
        old = os.environ.get('TZ')
        try:
            stamps = set()
            for tz in ('UTC', 'Asia/Tokyo', 'America/New_York'):
                os.environ['TZ'] = tz
                time.tzset()
                stamps.add(fatwrite.fat_time())
            self.assertEqual(stamps, {(b'\x00\x00', b'\x21\x28')})
        finally:
            if old is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old
            time.tzset()


if __name__ == '__main__':
    unittest.main()
