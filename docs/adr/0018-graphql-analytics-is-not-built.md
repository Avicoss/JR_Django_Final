# 18. GraphQL analytics is not built

Status: accepted (2026-08-31)

## Context

Section 3.9 of the assignment offers a GraphQL endpoint answering analytical questions --
revenue, order counts, average order value, popular products, stock levels, customer
activity -- and marks the whole section a bonus, saying in as many words that it may be
replaced by other improvements, naming wider test coverage and a CI/CD pipeline as
examples.

The plan carried it as a task and named `strawberry-graphql-django` as the library. That
name was never justified anywhere: the assignment's own text names Graphene, and no
record in this repository said why the plan disagreed. A decision nobody wrote down is a
decision nobody can review, which is what brought this to a document rather than to a
branch.

## Decision

The GraphQL endpoint is not built, and neither library is added.

Every question section 3.9 lists is already answered, from the same data, by the admin's
sales report: revenue, order count, average order value and the best-selling products
over a chosen period, plus a day-by-day series, each one aggregate query rather than a
loop. A GraphQL schema over `orders.selectors` would be a second interface to the same
functions with no second caller -- no mobile client, no reporting tool, no external
consumer exists or is planned. Section 11 of `docs/CONVENTIONS.md` rules out an interface
with one implementation and no second on the roadmap, and this would be one.

The substitution the assignment itself offers has already been delivered rather than
promised: test coverage sits above ninety-five per cent with a floor that fails the build
below it, and the pipeline runs the linters, the type checker, the suite, a migration
check, a schema check and an image build that starts the built image and asks it for a
page.

What the remaining effort buys instead is capability the shop does not have: discount
codes, and mail to a customer who left a full cart. Both are things an operating shop
needs and neither exists.

## Consequences

The checklist item for GraphQL stays unticked, and says it was declined rather than
missed, pointing here.

Nothing is foreclosed. The seam a GraphQL layer would attach to is `orders.selectors`,
which the admin report already reads through and which knows nothing about who is asking
-- `REVENUE_ORDER_STATUSES` and the three functions beside it are the whole surface. A
schema over them is an afternoon on the day a second consumer turns up, and that day is
what would justify it.

Declining the library question also means it stays open. Whoever revisits this decides
Graphene against Strawberry on the evidence then, rather than inheriting a name from a
plan; the one constraint this project would impose is `mypy --strict`, which the codebase
passes today and which a library built on type annotations makes easier to keep.
