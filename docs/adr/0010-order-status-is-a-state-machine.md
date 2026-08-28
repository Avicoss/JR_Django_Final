# 10. The order status is a state machine, guarded in Python

Status: accepted (2026-08-29)

## Context

The assignment gives the order a `status` field with five values. A plain character field
accepts any of them at any time, including the ones that make no sense: a delivered order
going back to pending, a cancelled one being shipped, a refund recorded against an order
that was never paid.

The stock ledger solved a similar problem with a database trigger, and the same question
arrives here: should the database enforce which status may follow which?

## Decision

Transitions are declared with `django-fsm-2` and the field is `protected`, so assigning
to `order.status` raises rather than writing. The permitted edges are the only edges:

    pending   -> paid, cancelled
    paid      -> shipped, cancelled
    shipped   -> delivered
    delivered -> (terminal)
    cancelled -> (terminal)

Shipped is deliberately not a source for cancellation. Goods that have left the warehouse
come back as a return — a different process, with its own stock movements and its own
refund. Calling that a cancellation would erase the fact that something was shipped.

`ConcurrentTransitionMixin` adds the current state to the `WHERE` clause of the update, so
a transition computed from a stale row fails instead of overwriting the newer one. This is
not defensive: delivery of payment notifications is at-least-once by ADR 0004, so the same
webhook arriving twice is normal operation, not an incident.

The graph is **not** duplicated in the database.

## Consequences

An impossible status change raises where it is attempted, and the transition methods are
the only vocabulary for changing an order, which makes the lifecycle readable in one place.

`QuerySet.update(status=...)` and hand-written SQL still reach past the machine. That hole
is left open knowingly, and it is the difference between this decision and ADR 0003. The
ledger's rule — a row is never modified — is one sentence that will hold for the life of
the project, so stating it twice, once in Python and once in SQL, costs nothing and cannot
drift. The transition graph is business logic that will grow: returns, partial shipment,
refunds and payment on account each add states and edges. A copy of it in PL/pgSQL would be
a second definition of the same rule in another language, to be kept in step by hand. The
day the two disagree is worse than the hole a trigger would have closed.

Two concurrent transitions now surface as an error, which means callers have to handle it.
Adding the mixin later — once checkout, payment webhooks and admin actions existed — would
have meant auditing every one of those call sites, so it is in from the start, while there
are none.
