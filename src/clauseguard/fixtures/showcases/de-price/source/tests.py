import unittest

from storefront import product_card


class StorefrontTests(unittest.TestCase):
    def test_launch_discount(self):
        card = product_card([20000] * 30, 12000)
        self.assertEqual(card, {"price": "120,00 €", "prior": "200,00 €", "badge": "-40%"})

    def test_price_increase(self):
        self.assertEqual(product_card([9900] * 30, 11900)["badge"], "")

    def test_missing_day(self):
        card = product_card([20000] * 29, 12000)
        self.assertEqual((card["prior"], card["badge"]), ("", ""))

    def test_unconfirmed_price(self):
        self.assertFalse(product_card([None] + [20000] * 29, 15000)["badge"])

    def test_price_label(self):
        self.assertEqual(product_card([20000] * 30, 14999)["price"], "149,99 €")
