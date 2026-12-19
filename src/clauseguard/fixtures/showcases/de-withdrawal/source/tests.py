import unittest

from withdrawal import confirm_withdrawal


class ReceiptTest(unittest.TestCase):
    def test_confirmation(self):
        queue = []
        request = {"email": "buyer@example.invalid", "statement": "Widerruf #A7, Lina K., buyer@example.invalid"}
        now = "2026-11-12T12:34:00+01:00"
        result = confirm_withdrawal(request, now, queue)
        self.assertEqual(result["received_at"], now)
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["to"], request["email"])
        self.assertIn(request["statement"], queue[0]["body"])
