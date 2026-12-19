"""Build the airline’s batch of payment instructions."""

from payout import settle


def payment_batch(approved_claims):
    return [settle(**case) for case in approved_claims]
