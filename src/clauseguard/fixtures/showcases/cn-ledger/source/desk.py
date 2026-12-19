"""Finance desk commands."""


def edit(db, ref, cents):
    with db:
        return db.execute("""UPDATE voucher SET amount_cents = ?
            WHERE source_ref = ? AND status = 'draft'""", (cents, ref)).rowcount == 1


def remove(db, ref):
    with db:
        return db.execute("""DELETE FROM voucher
            WHERE source_ref = ? AND status = 'draft'""", (ref,)).rowcount == 1
