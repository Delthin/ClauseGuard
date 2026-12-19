import unittest

from dispatcher import payment_batch


class PayoutTests(unittest.TestCase):
    def payout(self, minutes, prefers=False, signed=False):
        case = dict(claim_id="CDG-NYC", rerouted=minutes is not None,
                    arrival_delay_minutes=minutes, prefers_voucher=prefers,
                    voucher_agreement=signed)
        return payment_batch([case])[0]

    def test_no_alternative(self):
        self.assertEqual(self.payout(None), dict(claim_id="CDG-NYC", amount_eur=600, channel="bank_transfer"))

    def test_three_hours(self):
        self.assertEqual(self.payout(180)["amount_eur"], 300)

    def test_five_hours(self):
        self.assertEqual(self.payout(300)["amount_eur"], 600)

    def test_requested_voucher(self):
        self.assertEqual(self.payout(180, True, True)["channel"], "voucher")
