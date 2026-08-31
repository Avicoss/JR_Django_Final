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
releases, shipments, returns and stocktake corrections in either direction. A movement
records a kind, a positive quantity and a note. The kind carries the direction, so a
quantity is never signed and replaying the ledger needs no special case. Two cached
counters are kept alongside for fast reads — what is physically held and what is promised
to open orders — but the ledger is the source of truth.

A movement holds no foreign key to an order. Orders depend on stock; a link back would
close a cycle between the two modules, so the order side owns that reference.

Append-only is enforced by the database. A trigger refuses `UPDATE` on the ledger, which
`QuerySet.update()` and `bulk_update` would otherwise reach past the model. A mistake is
corrected by recording a compensating movement, never by editing history. `DELETE` stays
permitted so that removing a variant still cascades.

Three check constraints hold the counters: neither goes negative, and what is reserved
never exceeds what is held. The third is the ban on overselling, placed where no code can
argue with it.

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

Refusing to write stock down below what is already reserved means an administrator
correcting a count on a variant with open orders gets an error. That is the intended
answer: the reservations are released first, and the shop learns it has promised
something it cannot ship at the moment it is true rather than at the moment it ships.

An over-reservation surfaces as an `IntegrityError` from the constraint rather than as a
domain exception. The write primitive has no view on what to do about a refusal, and
translating it would hide which layer actually said no. Deciding is the checkout's job.

Concurrency is verified with actual concurrent requests. A test that trusts the code
proves nothing here.
