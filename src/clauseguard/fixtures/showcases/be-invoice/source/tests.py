import unittest
import xml.etree.ElementTree as ET

from billing import CBC, monetary_total


def parse(*args):
    return ET.fromstring(monetary_total(*args))


class ExportTests(unittest.TestCase):
    def test_total(self):
        self.assertEqual(parse(1200000).findtext(f"{{{CBC}}}PayableAmount"), "12000.00")

    def test_deposit_recorded(self):
        self.assertEqual(parse(1200000, 300000).findtext(f"{{{CBC}}}PrepaidAmount"), "3000.00")

    def test_rounding(self):
        self.assertEqual(parse(10001, 0, -1).findtext(f"{{{CBC}}}PayableAmount"), "100.00")

    def test_currency(self):
        self.assertTrue(all(field.get("currencyID") == "EUR" for field in parse(110000)))
