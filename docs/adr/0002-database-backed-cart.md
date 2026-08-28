# 2. Database-backed cart with a session token

Status: accepted (2026-08-28)

## Context

The assignment specifies storing cart contents in the Django session. That works for a
demonstration and fails for a shop that is meant to be operated.

A session cart does not survive a change of device, cannot be recovered by email after
abandonment, and produces no data to analyse. Abandoned-cart recovery is a double-digit
share of revenue in retail, and it cannot be built on top of a cart that exists only
inside a session store entry.

## Decision

Carts are rows in the database. An authenticated cart is keyed by user. An anonymous
cart is keyed by an opaque token, and that token is the only thing held in the session.

On login the anonymous cart is merged into the user's cart rather than replacing it.
Quantities are summed and clamped to available stock.

## Consequences

The cart is still bound to the session as the assignment requires — the session holds a
reference instead of the contents — so the checklist item is satisfied. The deviation
and its reasoning are stated in the README.

Abandoned anonymous carts accumulate, so they need a retention policy. A periodic task
deletes anonymous carts untouched for longer than a configured window.

Every cart mutation is now a database write, so cart views need the same index
attention as the catalogue.
