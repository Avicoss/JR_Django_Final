# 8. The email address is the identity, compared without case

Status: accepted (2026-08-28)

## Context

The account has no username. The email address is what the customer logs in with, what
a password reset is sent to, and what an order is looked up by when someone writes to
support.

RFC 5321 makes the local part of an address case sensitive. No mailbox provider a
customer of this shop actually uses treats it that way. If the database follows the RFC,
`Angler@example.com` and `angler@example.com` become two accounts: the customer
registers once, later types their address with a different capitalisation, is told the
password is wrong, registers again, and their order history is split across two rows
that nothing will ever join back together. Support cannot see it either, because the
lookup is exact.

## Decision

An address has one canonical form: trimmed and lowercased in full, local part included.

It is enforced twice, on purpose.

The model normalises in `save()` and in `clean()`, so no code path that goes through the
ORM can store anything else, whether it went through the manager or built the instance
itself.

The database carries `UniqueConstraint(Lower("email"))`, so a write that reached the
table without passing through the model is still refused. `unique=True` stays alongside
it: an index over `LOWER(email)` cannot answer `WHERE email = %s`, which is the shape of
the login lookup, and Django's own system check requires it for `USERNAME_FIELD`.

Anything that counts attempts against an account canonicalises the address first. Brute
force protection keyed on the raw string would be bypassed by varying capitalisation.

## Consequences

One person is one account, and the identity holds across registration, login, password
reset and order lookup without any of them agreeing on a convention separately.

Normalisation alone would be a hope, and the constraint alone would turn a preventable
condition into an error at insert time. Together the first stops it and the second
proves it stopped.

Three indexes sit on the column: the unique constraint, the functional unique index, and
the `varchar_pattern_ops` index Django creates for `unique=True`. That is more than the
column needs and is accepted as the cost of a lookup and a guarantee that want different
indexes.

An address that genuinely distinguishes case cannot be served. No such mailbox is
expected among the shop's customers, and the alternative splits real accounts to
accommodate a hypothetical one.

Addresses already stored keep the case they arrived with only until they are next saved.
There is no such data yet; if it ever appears, the migration that introduces the
constraint has to canonicalise and merge duplicates first.
