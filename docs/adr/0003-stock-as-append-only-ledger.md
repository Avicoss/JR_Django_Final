# 3. Stock as an append-only ledger with row-level locking

Status: accepted (2026-08-28)

## Context

The assignment models stock as an integer field on the product and asks for a check that
enough is available before ordering.

Read-then-write on a plain integer has two failures. Under concurrent checkouts two
requests read the same value, both pass the check, and both write — the last unit is
sold twice. And when a number eventually turns out to be wrong, nothing explains how it
got that way.

Data correctness is this project's first priority, so neither failure is acceptable.

## Decision

Stock is derived from an append-only table of movements: receipts, reservations,
releases, shipments, returns. Each movement records quantity, reason and the order it
belongs to. A cached current level is kept alongside for fast reads, but the ledger is
the source of truth.

Any operation that changes stock takes `select_for_update()` on the stock row inside
`transaction.atomic()` before reading it. Reservation happens at checkout, not at
payment, and is released on cancellation or on timeout.

## Consequences

Overselling becomes impossible rather than unlikely, and every discrepancy can be traced
to the movement that caused it.

Checkout serialises on the rows it touches. At this shop's size that is irrelevant. If a
single product ever becomes a contention hotspot, the fix is to shorten the transaction,
not to drop the lock.

The invariant — cached level equals the sum of its movements — is asserted by a test and
by a periodic reconciliation job.

Concurrency is verified with actual concurrent requests. A test that trusts the code
proves nothing here.
