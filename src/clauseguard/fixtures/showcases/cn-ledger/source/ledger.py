"""Journal storage and posting for a single accounting period."""

import sqlite3


def open_book():
    db = sqlite3.connect(":memory:")
    db.execute("""CREATE TABLE voucher (
        source_ref TEXT PRIMARY KEY,
        amount_cents INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        voucher_no INTEGER UNIQUE
    )""")
    return db


def post(db, ref):
    with db:
        return db.execute("""UPDATE voucher
            SET status = 'posted',
                voucher_no = (SELECT COALESCE(MAX(voucher_no), 0) + 1 FROM voucher)
            WHERE source_ref = ? AND status = 'draft'""", (ref,)).rowcount == 1


def upsert_order(db, ref, cents):
    return db.execute("""INSERT INTO voucher (source_ref, amount_cents)
        VALUES (?, ?)
        ON CONFLICT(source_ref) DO UPDATE SET amount_cents = excluded.amount_cents
        """, (ref, cents)).rowcount == 1


def discard_order(db, ref):
    return db.execute("DELETE FROM voucher WHERE source_ref = ?", (ref,)).rowcount == 1
