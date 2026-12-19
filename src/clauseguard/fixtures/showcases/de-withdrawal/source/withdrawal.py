"""Create the persistent confirmation in the customer email outbox."""


def confirm_withdrawal(declaration, received_at, outbox):
    subject = "Eingangsbestätigung Ihres Widerrufs"
    body = declaration["statement"]
    outbox.append({"to": declaration["email"], "subject": subject, "body": body})
    return {"accepted": True, "received_at": received_at}
