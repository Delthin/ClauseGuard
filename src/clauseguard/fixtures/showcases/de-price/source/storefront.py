"""Render the price line and promotional label on the product card."""

from pricing import campaign_offer


def euro(cents):
    return f"{cents // 100},{cents % 100:02d} €"


def product_card(daily_cents, price_cents):
    offer = campaign_offer(daily_cents, price_cents)
    card = {"price": euro(offer["price_cents"]), "prior": "", "badge": ""}
    if offer["prior_cents"] is not None and offer["percent_off"]:
        card["prior"] = euro(offer["prior_cents"])
        card["badge"] = f'-{offer["percent_off"]}%'
    return card
