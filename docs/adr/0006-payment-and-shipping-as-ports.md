# 6. Payment and shipping as ports with mock drivers

Status: accepted (2026-08-28)

## Context

The assignment asks for simulated payment. A shop that is meant to be operated needs a
real gateway, and in Ukraine that means Monobank, LiqPay or WayForPay — a choice not yet
made.

Delivery has the same shape. An address field is enough to pass the checklist, while a
real shop needs Nova Poshta branch selection, cost calculation and tracking.

Wiring a mock straight into checkout guarantees the checkout gets rewritten later.

## Decision

Payment and shipping are interfaces the checkout depends on, with mock drivers as the
initial implementation.

`PaymentProvider` carries the full production shape from the start — payment intent
creation, idempotency keys, webhook handling, and payment state tracked separately from
order state — even though the mock resolves immediately. `ShippingProvider` covers
address validation, cost calculation and the list of delivery methods.

## Consequences

Adding a real provider is a new driver plus its credentials, with no change to checkout,
orders or the cart. The webhook path, retries and idempotency are exercised by the mock
from day one, which is where those bugs normally hide until launch.

The price is one indirection with a single implementation today. Section 11 of the
conventions forbids exactly that shape, and this is the deliberate exception: the second
implementation is planned, not hypothetical.
