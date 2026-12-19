"""Price fields for a public campaign on a German consumer storefront."""


def campaign_offer(daily_cents, price_cents):
    """Return a shelf price, a comparison price and a whole-percent badge."""
    offer = {"price_cents": price_cents, "prior_cents": None, "percent_off": None}
    if len(daily_cents) < 30 or any(p is None for p in daily_cents[-30:]):
        return offer

    previous = daily_cents[-1]
    if price_cents >= previous:
        return offer

    offer["prior_cents"] = previous
    offer["percent_off"] = (previous - price_cents) * 100 // previous
    return offer
