"""Apply a batch of sales events to the finance book."""

from ledger import discard_order, upsert_order


def apply_batch(db, events):
    written = []
    with db:
        for event in events:
            ref = event["ref"]
            if event["type"] == "cancel":
                changed = discard_order(db, ref)
            else:
                changed = upsert_order(db, ref, event["cents"])
            written.append(changed)
    return written
