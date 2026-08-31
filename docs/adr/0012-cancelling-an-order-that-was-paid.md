# 12. Cancelling an order that was paid

Status: accepted (2026-08-30)

## Context

An order can be called off by the customer, by the shop, or by the timeout that reaps
unpaid checkouts — sometimes by two of them at the same moment. Every one of those
releases the stock the order was holding, and releasing it twice invents goods that do
not exist and oversells them to the next customer.

If the order was paid, calling it off also means giving the money back, and the gateway
that has to give it back can refuse, be unreachable, or answer after a delay.

## Decision

The status moves first and the stock second, in the lock order ADR 0003 fixed: the order
row, then the stock rows by ascending variant id. Whoever loses the race is stopped by
the optimistic lock on the transition before touching a shelf, so a second release is not
prevented by a check but is unreachable.

The refund runs from an outbox consumer, not inside the cancelling transaction. Its
gateway key is **derived** from the payment rather than drawn at random —
`refund-<payment>-<event>` — because unlike every other key in this project it does not
authorise an action someone might repeat. It names an action already decided, and it has
to come out the same after a crash between calling the gateway and recording the answer.

A refund row is written after the gateway agrees and is never updated, so a repeat is a
repeated insert and the unique constraint is what refuses it. That is the lesson of ADR
0006's payment work restated: a row created in advance and filled in later makes its
constraint decorative.

The cap — a refund never exceeds its payment — is a trigger, not a check constraint. It
is a rule about two rows in two tables, and copying the amount onto the refund to make it
checkable in one row would create a second place where the truth lives. It compares with
`<=`, so a partial refund is a service that does not exist yet rather than a migration
that will be needed.

**A refund the gateway refuses does not undo the cancellation.** The order stays
cancelled and the payment is flagged for a person to settle.

## Consequences

The shop can owe money it has not yet returned, and that state is visible rather than
inferred: the flag `Payment.needs_manual_review` already meant exactly this since
payments were built, and the admin sorts those rows to the top.

The alternative was refunding inside the cancelling transaction and rolling everything
back on refusal. It is worse twice over. It puts an HTTP round trip inside a transaction
holding the order row and every stock row of the order — the failure ADR 0006 names for
the shipping quote. And it cannot be unwound: if the gateway pays out and the commit then
fails, the money has moved and the record that would stop a second refund is gone.

The cancellation is the part the customer is waiting on and the part that frees goods for
somebody else, so it commits; the money becomes a durable obligation in the outbox, which
is what the outbox is for.

A derived refund key can be reconstructed by anyone who can read the payment row. That is
not a weakness, because it opens nothing: it identifies a refund the shop has already
decided to pay, and the gateway will not act on it twice.
