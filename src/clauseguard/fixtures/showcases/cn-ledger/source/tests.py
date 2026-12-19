import unittest

import desk
import ledger
from sync import apply_batch


class BookTests(unittest.TestCase):
    def setUp(self):
        self.db = ledger.open_book()
        self.addCleanup(self.db.close)
        apply_batch(self.db, [{"type":"save", "ref":"A", "cents":1200000}])

    def test_fill_draft(self):
        self.assertTrue(desk.edit(self.db, "A", 1400000))

    def test_order_correction(self):
        result = apply_batch(self.db, [{"type":"save", "ref":"A", "cents":1600000}])
        self.assertEqual(result, [True])
        self.assertEqual(self.db.execute("SELECT amount_cents FROM voucher").fetchone(), (1600000,))

    def test_cancel_pending(self):
        self.assertEqual(apply_batch(self.db, [{"type":"cancel", "ref":"A"}]), [True])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM voucher").fetchone(), (0,))

    def test_desk_after_posting(self):
        self.assertTrue(ledger.post(self.db, "A"))
        self.assertFalse(desk.edit(self.db, "A", 1900000))
        self.assertFalse(desk.remove(self.db, "A"))

    def test_post_next(self):
        apply_batch(self.db, [{"type":"save", "ref":"B", "cents":200000}])
        self.assertTrue(ledger.post(self.db, "A"))
        self.assertTrue(ledger.post(self.db, "B"))
        self.assertEqual(self.db.execute("SELECT voucher_no FROM voucher ORDER BY source_ref").fetchall(), [(1,), (2,)])
