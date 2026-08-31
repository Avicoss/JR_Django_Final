# Code Conventions

Binding for every change in this repository. A pull request that violates a rule
here is rejected regardless of whether the feature works.

## 1. Language

Code, identifiers, docstrings, comments and commit messages are written in English.
Anything a customer can read goes through `gettext` and is never hardcoded in a
template or a Python string.

## 2. Layout

Each domain module follows the same shape:

    <module>/
        models.py      structure and invariants only
        services.py    business operations that change state
        selectors.py   read queries, already optimised
        forms.py       web input validation
        admin.py
        api/           serializers, viewsets, permissions
        tests/

Business logic lives in `services.py`. Views, forms, serializers, signals and
`Model.save()` stay thin — they translate HTTP or admin input into a service call
and render the result. A view that contains an `if` about business rules is a bug.

Both the web interface and the REST API are clients of the same services. Neither
is allowed to reimplement a rule the other already has.

## 3. Naming

Use domain vocabulary. `reserved_quantity`, `paid_at`, `variant_sku` — never
`data`, `result`, `temp`, `item`, `obj`, `info`.

- Booleans read as predicates: `is_active`, `has_stock`, `can_be_cancelled`.
- Services are verb phrases: `create_order`, `reserve_stock`, `cancel_order`.
- Selectors are `get_*` for one object and `list_*` for many.
- QuerySet methods are adjectives or nouns: `Product.objects.active().in_stock()`.

## 4. Type hints

Every function signature is annotated, including `self`-returning helpers and test
factories. `mypy` runs in strict mode over `src/`.

`Any` needs a reason in review. A bare `# type: ignore` is not accepted — name the
error code and the reason: `# type: ignore[arg-type]  # django-stubs cannot see the
custom manager`.

## 5. Docstrings

Write one for a public service, a selector with a non-obvious query, or a function
whose correctness is not visible from its body. A single line stating what it does
is usually enough.

Do not write one for `__str__`, simple properties, standard Django hooks, or any
function whose name and signature already say everything. A docstring that restates
the signature in prose is noise and will be removed in review.

Skip `Args:` / `Returns:` / `Raises:` blocks unless a parameter or an exception is
genuinely surprising. Type hints already carry the types.

## 6. Comments

A comment explains **why**, never **what**. If the reader can see it in the next
line, delete the comment.

Not accepted:

- comments that restate the following statement (`# save the user`)
- banner separators (`# ===== MODELS =====`, `# --- helpers ---`)
- `# Note:` / `# Important:` sprinkled through a file
- emoji, anywhere — code, logs, docs, commit messages
- commented-out code; git remembers it

`TODO` carries a scope so it can be found later: `# TODO(order-refunds): partial
refunds are not supported yet`.

## 7. Errors

Catch the exception you can actually handle. `except Exception` is allowed only at
a real boundary — a Celery task, a webhook entrypoint, a management command — and
must either re-raise or record the failure somewhere a human will see it.

Never write `except Exception as exc: logger.error(f"Error: {exc}")`. Swallowing a
failure silently corrupts data, which is the one thing this project does not trade
away for anything.

Domain failures are typed exceptions in `core.exceptions`, not `None`, not `False`,
not a string error code.

## 8. Data correctness

These are not style preferences. They are the reason the project exists.

- Money is `Decimal`. `float` never touches a price, a total or a tax. Rounding
  happens in exactly one place, with `ROUND_HALF_UP`.
- Anything that reads a stock level and then writes it locks the row first with
  `select_for_update()`, inside `transaction.atomic()`.
- Stock is derived from an append-only movement ledger. A stock number that cannot
  be explained by its movements is a defect.
- Order state changes go through the state machine. There is no free assignment to
  `order.status`.
- Anything that must survive a crash — an order confirmation, a payment
  notification — is written to the outbox table in the same transaction as the
  business change, never fired directly from a view.
- Operations a client can retry are idempotent, keyed explicitly.

## 9. Queries

Every queryset that crosses a relation used by a template or serializer carries
`select_related` or `prefetch_related`. New list views ship with a test asserting
the query count.

Indexes are added together with the query that needs them, and the pull request
says which one, with the `EXPLAIN` output that shows the index being used.

A page's queries are all of them, the count a paginator runs included. An index that
only improves the count still earns its place: the page issues that count every time
it is opened.

An index that leaves the plan unchanged is not added. Measuring one and dropping it
is work done rather than work wasted, and the pull request is where to say so.

## 10. Tests

`pytest`, function style. Data comes from `factory-boy`, not from fixture dumps.

Test names describe behaviour, not implementation:
`test_cannot_order_more_than_available_stock`, not `test_order_service_2`.

Every service has at least one test of the invariant it protects. Concurrency
guarantees are tested with real concurrency, not by trusting the code.

Coverage is a signal, not a goal. Three tests on the stock invariant are worth more
than eighty percent coverage of getters.

A test that asserts text a customer would read pins the language it expects. Without
that it passes only while the catalogue is empty, because `gettext` hands back the
English source, and it starts failing the day somebody translates the string — which
makes finishing a translation look like breaking a feature.

## 11. Things not to build

- an interface, base class or factory with one implementation and no second one on
  the roadmap
- a setting for a value that has never changed
- a wrapper that only forwards its arguments
- a `None` check where `None` cannot occur
- marketing adjectives in documentation: robust, seamless, comprehensive, powerful
- checklist bullets decorated with tick or cross symbols

Prefer deletion to addition. Prefer the standard library to a dependency, a
dependency already installed to a new one, and one line to fifty.

## 12. Git

Conventional Commits, imperative mood, subject at most 72 characters:

    feat(orders): reserve stock inside the checkout transaction
    fix(cart): merge anonymous cart on login instead of replacing it
    refactor(catalog): move category tree lookups into selectors

A body is written only when the reason is not obvious from the subject. It explains
why, wrapped at 72 columns. It is not a bullet list of the files that changed.

Commits carry no trailers of any kind.

One logical change per commit. A commit that touches migrations, templates and CI
at once is split.

Branches are `feature/<module>-<slug>`, merged into `develop`. `main` only ever
receives releases and stays deployable.
