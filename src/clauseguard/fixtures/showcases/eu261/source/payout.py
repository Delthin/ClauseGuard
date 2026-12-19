"""Settlement for approved CDG–JFK cancellation claims."""


def settle(claim_id, rerouted, arrival_delay_minutes, prefers_voucher, voucher_agreement):
    amount = 600
    if rerouted and arrival_delay_minutes // 60 <= 4:
        amount //= 2

    channel = "voucher" if prefers_voucher else "bank_transfer"
    return {"claim_id": claim_id, "amount_eur": amount, "channel": channel}
