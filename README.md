# KLEV

An online fishing tackle shop for the Ukrainian market, built on Django: a
server-rendered storefront for customers, a REST API for external clients, and a
PostgreSQL-backed domain layer shared by both. The storefront speaks Ukrainian, Russian
and English; prices are in hryvnia.

## Stack

Python 3.13 · Django 5.2 LTS · Django REST Framework · PostgreSQL 17 with psycopg 3 ·
Redis for cache and sessions · Celery with a transactional outbox · HTMX and Alpine.js
on the storefront · MinIO for object storage · Docker Compose for local development.

Dependencies are managed with `uv` and locked in `uv.lock`. Linting and formatting run
through `ruff`, type checking through `mypy` in strict mode, tests through `pytest`.

## Running it

Docker and Docker Compose are the only prerequisites.

```
docker compose up
```

That starts the application, PostgreSQL, Redis, a Celery worker, the Celery beat
scheduler, MinIO for object storage and Mailpit for outgoing mail. Migrations are
applied and the translation catalogues compiled on every boot, so a fresh clone needs no
manual step.

| Service | Address |
|---|---|
| Storefront | http://localhost:8000 |
| Admin | http://localhost:8000/admin/ |
| API documentation | http://localhost:8000/api/docs/ |
| API schema | http://localhost:8000/api/schema/ |
| Mailpit — captured mail | http://localhost:8025 |
| MinIO console | http://localhost:9001 |
| PostgreSQL | localhost:55432 |
| Redis | localhost:56379 |

The database and Redis are published on non-default ports so they do not collide with a
local installation.

No mail leaves the machine: Mailpit accepts everything the shop sends — order
confirmations, payment receipts, password resets — and shows it at the address above.

### Demo data

```
docker compose exec web python manage.py seed_catalog
```

That writes 23 categories, 32 brands, 200 products with their variants, placeholder
photographs and opening stock. `--count N` seeds fewer, `--purge` removes everything a
previous run created.

### An account to sign in with

```
docker compose exec web python manage.py createsuperuser
```

The admin is operated through three groups — Catalogue, Support and Warehouse — created
by `core.migrations.0003_staff_roles`. A member of staff is given one of them instead of
`is_superuser`; each holds only the permissions that role needs.

## Configuration

Every setting is read from the environment; nothing is hardcoded and no secret has a
default. `.env.example` documents each variable and is used as a fallback so that a
fresh clone starts without any manual step.

For anything other than local development, copy it and replace the values:

```
cp .env.example .env
```

The production settings refuse to start while `DJANGO_SECRET_KEY` still holds the
placeholder from the example file.

These have no default at all, and the application refuses to start without them:

    DJANGO_SECRET_KEY        DATABASE_URL             REDIS_URL
    AWS_ACCESS_KEY_ID        AWS_SECRET_ACCESS_KEY    AWS_STORAGE_BUCKET_NAME
    EMAIL_HOST               PAYMENT_WEBHOOK_SECRET

`PAYMENT_WEBHOOK_SECRET` is the only lock on the public payment webhook, which is
unauthenticated by design because the caller is a payment gateway. A default the
repository knows would be the same as no lock, so there is none.

Compose reads `.env.example` as a fallback and therefore starts a fresh clone without
any of them being set. Anything run outside Compose reads `.env` alone, and each of
these has to be in it.

## The REST API

Documented at `/api/docs/`, generated from the code by drf-spectacular. The storefront
authenticates with sessions, as the assignment requires; API clients use JSON Web
Tokens. ADR 0013 records what each of the two grants.

Create an account, or use one that already exists:

```
curl -X POST http://localhost:8000/api/users/register/ \
     -H "Content-Type: application/json" \
     -d "{\"email\": \"angler@example.com\", \"password\": \"correct horse battery\"}"
```

Exchange the address and password for a token pair:

```
curl -X POST http://localhost:8000/api/users/login/ \
     -H "Content-Type: application/json" \
     -d "{\"email\": \"angler@example.com\", \"password\": \"correct horse battery\"}"

{"access": "eyJhbGciOi...", "refresh": "eyJhbGciOi..."}
```

The access token is sent on every later request and expires five minutes after it was
issued:

```
curl http://localhost:8000/api/orders/ -H "Authorization: Bearer <access>"
```

`POST /api/users/refresh/` trades a refresh token for a new pair and blacklists the one
spent, so each refresh token works once. `POST /api/users/logout/` blacklists a refresh
token outright. Nothing can call back an access token already issued, which is why its
lifetime is short.

The rest of the API, in outline:

| Address | Methods | What it is |
|---|---|---|
| `/api/products/` | GET | Catalogue listing: filters, search, ordering, pagination |
| `/api/products/<id>/` | GET | One product with its variants |
| `/api/products/<id>/reviews/` | GET, POST | Reviews; posting one needs a delivered order for that product |
| `/api/cart/` | GET, POST, PATCH, DELETE | The caller's cart |
| `/api/cart/items/<sku>/` | DELETE | Remove one line |
| `/api/orders/` | GET, POST | Order history; place an order from the cart |
| `/api/orders/<number>/` | GET, PATCH, DELETE | One order, and cancelling it |

A caller sees and changes only their own cart, orders and reviews.

`POST /api/orders/` requires an `Idempotency-Key` header. A retry carrying a key that
already placed an order returns that order rather than placing a second one; a key that
placed an order for a different account is refused.

## Development

```
make up          build and start the stack
make down        stop it
make migrate     apply migrations
make test        run the test suite
make lint        ruff check and format check
make typecheck   mypy
make shell       Django shell inside the container
```

The checks, spelled out:

```
docker compose exec web pytest
uv run ruff check src tests manage.py
uv run ruff format --check src tests manage.py
uv run mypy src
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web python manage.py spectacular --fail-on-warn --file /dev/null
```

The test suite runs against PostgreSQL, so it needs the stack up. Coverage is reported
by `pytest-cov` and the run fails below 95 percent. The same six checks run in GitHub
Actions on every push to `main` or `develop` and on every pull request
(`.github/workflows/ci.yml`).

Adding or changing a string a customer reads means regenerating the catalogues and
filling in both languages:

```
docker compose exec web python manage.py makemessages --all --ignore=.venv
```

`src/core/tests/test_translations.py` fails on an entry left empty and on one
`makemessages` guessed by similarity.

## Layout

```
src/
    config/      settings split by environment, URLs, Celery, WSGI and ASGI
    core/        shared primitives: money, base model, domain errors, the outbox,
                 rate limiting, the admin site and its analytics page
    users/       accounts, sessions, JWT, addresses, password reset
    catalog/     categories, brands, products, variants, search, SEO, sitemaps
    inventory/   the stock ledger: receipts, stocktakes, reservations
    cart/        the cart and its lines
    orders/      checkout, orders, the status state machine, order history
    payments/    the payment port, its mock driver, the webhook, refunds
    shipping/    the shipping port and its mock driver
    reviews/     product reviews, allowed only after a delivered order
    locale/      uk and ru message catalogues
    templates/   storefront, admin overrides, email bodies
    static/      CSS, JavaScript, fonts, vendored htmx and Alpine
manage.py
docs/
    adr/             architecture decision records
    CONVENTIONS.md   the conventions every change follows
    CHECKLIST.md     the assignment's checklist, item by item
tests/               cross-module smoke tests
```

Each domain module keeps the same shape: `models.py` holds structure and invariants,
`services.py` holds operations that change state, `selectors.py` holds read queries, and
views, forms and serializers stay thin. The storefront and the REST API are two clients
of the same services — neither reimplements a rule the other already has.

## Design decisions

`docs/adr/` holds fourteen architecture decision records. Each states the problem, the
decision and what it costs, so that a decision can be argued with on its reasons rather
than rediscovered from the code. Read the record before changing what it settles.

Three are worth knowing before reading the code:

**The cart lives in the database, not in the session** (ADR 0002). The session holds
only a token pointing at it.

**Stock is an append-only ledger of movements, not a counter** (ADR 0003). Reading an
integer and writing it back sells the last unit twice under concurrent checkouts, and
gives no way to explain a wrong number afterwards. Every operation that changes stock
locks the row first.

**Side effects go through a transactional outbox** (ADR 0004). Confirmation mail and
payment notifications are written to a table inside the same transaction as the business
change, then published by a dispatcher. If the transaction rolls back no message is
sent; if it commits the message is delivered even if the broker was briefly unavailable.

## Where this departs from the assignment

Two departures were agreed before the code was written. The full list, with the reason
for each, is in `docs/CHECKLIST.md`.

**The cart is stored in the database rather than in the session contents.** The session
carries the cart's token, so the cart is still bound to the session as section 3.3 asks.
A session cart does not survive a change of device, cannot be recovered by email after
abandonment, and produces nothing to analyse.
`docs/adr/0002-database-backed-cart.md`.

**Kubernetes manifests are the last stage of the work, not the first.** The assignment
requires `docker compose up` to work on a clean machine, and it does. What horizontal
scaling actually costs is not the manifests but every assumption about process-local
state baked into the code, so the application is written stateless from the first commit
— sessions in Redis, media in object storage, no process-local state — leaving the
manifests as the only remaining work. `docs/adr/0007-stateless-application.md`.
