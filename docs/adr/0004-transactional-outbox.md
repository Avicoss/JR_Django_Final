# 4. Transactional outbox for side effects

Status: accepted (2026-08-28)

## Context

Placing an order has to send a confirmation to the customer and a notification to the
shop. Sending inline blocks the checkout response on an SMTP round trip.

Handing the work to Celery directly from the view has a subtler problem: the task is
published before the transaction commits, so a worker can pick it up and find no order,
or the transaction can roll back after the message is already in flight.

Redis, chosen as the broker for its speed, can also lose a message outright.

## Decision

Side effects that must not be lost are written to an `outbox` table inside the same
transaction as the business change. A dispatcher polls unprocessed rows and publishes
them, marking each as sent only after the broker accepts it.

Consumers are idempotent, keyed by the outbox row identifier, because at-least-once
delivery means a message can arrive twice. The identifier always wins over the payload,
so a payload that carries a key of the same name is refused when it is enqueued rather
than silently overwriting it.

A consumer marks its work done **after** doing it, never before. Marking first and then
failing to send leaves a row that reads "delivered" with nothing delivered, and nobody
ever finds out; sending first and then failing to mark delivers twice, which the customer
notices and forgives. This project ranks a lost message above a duplicated one, so the
order is not negotiable, and a consumer that cannot be replayed safely is a consumer that
is not finished.

A message carries the language its text should be written in. The worker has no request
and no active locale, so a consumer that asks Django which language is current gets the
site default and quietly writes to a Ukrainian customer in the wrong one. Mail to a
customer uses the language stored with the thing it is about; mail to the shop's own staff
uses the shop's, whoever placed the order.

Retries are bounded. A message that has failed a configured number of times is marked
dead and stops being selected. This is not tidiness: the dispatcher takes the oldest
unpublished rows first, so a message that can never be published stays permanently at
the front of the queue. Enough of them fill the batch, and delivery stops for everything
else without any error being raised. Dead messages stay in the table with their last
error and are visible in the admin.

## Consequences

If the order transaction rolls back, the outbox row rolls back with it and no email is
sent. If it commits, the message is delivered even if Redis was unavailable at that
moment. The durability guarantee comes from PostgreSQL rather than from the broker.

The cost is one extra table, a dispatcher process, and a delivery delay bounded by the
polling interval. Only latency-insensitive work belongs here; anything that has to be
synchronous does not.

A dead message is a message nobody received. The ceiling converts a silent stall into a
visible row, which is an improvement, but it still needs someone to look. Dead messages
accumulating is an operational signal, not a resolved state.

There is one gap this table does not close, and it is a deployment gap rather than a
design one. The dispatcher marks a row published once the broker has accepted it. A
worker that does not know the task then answers the delivery with an unregistered-task
error, and the row already reads as delivered — the message is gone, and the outbox says
it arrived. Workers therefore learn a new consumer **before** the code that enqueues it
starts running, and a worker already up is restarted when a consumer is added. This was
found the honest way: an order was cancelled, the refund never left, and the outbox
showed success.

Publishing happens while the batch holds its row locks, so the broker connection is
given an explicit timeout. A broker that hangs instead of failing would otherwise keep
the transaction open, holding connections and blocking vacuum.

Because durability no longer depends on the broker, Redis remains a reasonable choice
and a heavier message broker is not needed.
