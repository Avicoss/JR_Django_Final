# 19. A discount is a redemption row, counted under the code's own lock

Status: accepted (2026-08-31)

## Context

A discount code has a limit on how often it may be spent, in total and per customer. The
obvious implementation is a `times_used` column that the checkout increments, and it is
the same mistake ADR 0003 refused for stock: two checkouts read the same number, both
pass the check, and both write. The last use of a code is sold twice, and unlike an
oversold rod there is no shelf to discover it on -- the shop simply gives away more money
than it decided to.

A counter fails a second way as well. When the total eventually looks wrong, nothing
explains it, and nobody can answer "who used this code" from a number. And it cannot be
made idempotent: `place_order` is safe to repeat by design, and a retried checkout that
incremented a counter a second time would be indistinguishable from a second customer.

`orders_order.discount_amount` and `order_total_matches_its_parts` have been in the
schema since the order was first modelled, so where the money goes was already decided.
What was not decided is what a code is, who may spend it, and what happens to a use when
the order it was spent on is called off.

## Decision

**A redemption is a row.** `promotions_discountredemption` carries the code, the order
and the customer. How many uses a campaign has left is `usage_limit` minus the rows that
are outstanding, computed on every read, never stored. The per-customer limit is the same
count with the customer added to it.

**Both counts happen under the code's row lock.** `promotions.selectors.lock_discount_code`
takes `SELECT ... FOR UPDATE` on the campaign, and everything that follows -- the window,
the two limits, the threshold, and the insert that records the new redemption -- happens
inside the transaction that places the order and while that lock is held. Two customers
reaching for the last use are serialised on that row: the second counts what the first
actually did rather than what it read a moment earlier.

**The lock order is fixed, and this is the row that was added to it.** Every transaction
in this project now takes, in this order: the cart row (a checkout) or the order row (a
cancellation), then the discount code, then the stock rows by ascending variant id. The
cancellation path takes the discount code between the status transition and
`release_reservation` for exactly this reason. No transaction takes any two of them the
other way round, so a checkout spending a code and a cancellation releasing the same one
queue rather than deadlock.

**A retried checkout spends one use, and a unique constraint is why.** Two constraints
chain: `order_idempotency_key_unique` allows one order per key, and
`DiscountRedemption.order` is a one-to-one, which allows one redemption per order. Neither
is a check the application performs and could lose a race over. The pre-check inside the
cart lock is an optimisation that returns the first order early; the constraint is what
holds when two requests carrying one key arrive at once, and the loser's redemption goes
down with its transaction.

**A cancellation releases the redemption, whatever the reason for it.** The customer did
not receive the goods, so the code was not spent. `released_at` is written and the row
stops being counted. It is not deleted: deleting it would lose precisely what a counter
already could not say -- that this order carried this code, and when.

**Percentage and fixed amount are two nullable columns with a check, not one value beside
a discriminator.** They are not the same kind of number. A percentage is dimensionless
and can never exceed a hundred; a fixed amount is money in the shop's currency with no
upper bound. In one column neither range could be stated to the database without an OR
over the discriminator, and every reader would have to consult a second column before it
knew what it was holding. Two columns let `discount_code_percentage_within_bounds` and
`discount_code_amount_positive` each say one thing, and reduce "exactly one of them" to a
single check the table enforces on its own.

**Every refusal has its own type and its own stable code**: unknown, not yet valid,
expired, exhausted, already used by this customer, below the campaign's threshold, worth
more than the items. The storefront prints a different sentence for each because they are
seven different things to do next, and the API publishes them as seven codes because a
client that had to tell them apart by reading an English sentence would have no contract.

**The discount applies to the items subtotal and never to shipping**, both in what comes
off and in what qualifies: a code that quietly made delivery free would be a second policy
nobody decided. A discount worth more than that subtotal is refused by
`DiscountExceedsOrder` before the order is built, so `order_total_price_not_negative`
stays the backstop it was rather than becoming the thing a customer meets.

**The code is matched without case, through a functional unique index.** `UPPER(code)` is
unique, and the model canonicalises to trimmed upper case in `save()` and `clean()` --
ADR 0008's two defences, in the case a printed leaflet uses. Unlike the email address
there is no `unique=True` alongside: nothing looks a discount code up exactly, so one
index serves the uniqueness and the query together.

**Creating a campaign stays with a superuser; Support may read one.** No existing role is
about pricing -- Catalogue is walled off from money by name, Warehouse is the shelf -- and
giving money away is the same class of decision as the sales analytics page, which no role
reaches. What Support does need is the other half: a customer writes in asking why they
were charged what they were charged, and the answer is on these two pages.
`core/migrations/0005_support_reads_discount_codes.py` grants the two view rights, as a
new copy of the whole role table.

## Consequences

Spending the last use of a code twice becomes impossible rather than unlikely, and every
discount the shop ever gave can be traced to the order and the customer that took it.

Checkouts that carry the same code serialise on one row. A campaign is a hotter row than
any single variant, because every customer in a campaign reaches for the same one, and
that is the cost of the guarantee. The critical section is three counts and an insert with
no network call in it, and the per-customer count is answered from a column copied onto
the redemption rather than a join to `orders_order`, so the busiest table in the shop stays
outside it. If a campaign ever becomes a real contention point the fix is to shorten the
section further, not to drop the lock.

`promotions` depends on `orders` and `orders.services` calls back into
`promotions.services`, which is the one place this project's one-way module rule bends.
It bends knowingly: a redemption is a fact about an order, so the foreign key can only
point that way, and a discount has to be priced inside the transaction that places the
order, so it cannot be an outbox message the way ADR 0012's refund is -- a message cannot
hand back a number the order needs before it exists. There is no import cycle, because
`orders.models` imports nothing from `promotions` and the two halves meet in different
layers.

The checkout page's preview is not a promise. It reads without the lock, so a code with
one use left previews for two customers and only one of them gets it; the second is told
at submission. That is the same relationship `cart.selectors.map_available_quantities` has
with the reservation, and the alternative -- taking a write lock on a campaign every time
somebody types in a field -- is worse.

Both limits are required columns and both ends of the validity window are, so there is no
uncapped campaign and no campaign that never ends. A shop that wants an effectively open
cap writes a large number, and the checkout keeps one unconditional rule instead of two
with a null branch between them. Stopping a leaked code needs no new field either: move
`valid_until`.

The order does not copy the code onto itself the way it copies `shipping_method_name`.
Which campaign an order used is on the redemption row, which is `PROTECT`ed at both ends
and therefore always there to be read; a column on `orders_order` would be a second place
for the same fact, and adding one to a table every checkout writes is precisely the
migration ADR 0017 was written about.
