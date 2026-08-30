# Fishing tackle shop

An online shop built on Django: a server-rendered storefront for customers, a REST API
for external clients, and a PostgreSQL-backed domain layer shared by both.

## Stack

Python 3.13 · Django 5.2 LTS · Django REST Framework · PostgreSQL 17 · Redis · Celery ·
HTMX and Alpine.js on the storefront · Docker Compose for local development.

Dependencies are managed with `uv` and locked in `uv.lock`. Linting and formatting run
through `ruff`, type checking through `mypy` in strict mode, tests through `pytest`.

## Running it

Docker and Docker Compose are the only prerequisites.

```
docker compose up
```

That starts the application, PostgreSQL, Redis, a Celery worker, the Celery beat
scheduler, MinIO for object storage and Mailpit for outgoing mail. Migrations are
applied automatically on the first boot.

| Service | Address |
|---|---|
| Storefront | http://localhost:8000 |
| Admin | http://localhost:8000/admin/ |
| API schema | http://localhost:8000/api/schema/ |
| API documentation | http://localhost:8000/api/docs/ |
| Mailpit — captured mail | http://localhost:8025 |
| MinIO console | http://localhost:9001 |
| PostgreSQL | localhost:55432 |
| Redis | localhost:56379 |

The database and Redis are published on non-default ports so they do not collide with a
local installation.

To create an administrator:

```
docker compose exec web python manage.py createsuperuser
```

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

The test suite runs against PostgreSQL, so it needs the stack up. Coverage is reported
by `pytest-cov`.

## Layout

```
src/
    config/      settings split by environment, URLs, Celery, WSGI and ASGI
    core/        shared primitives: money, base model, domain errors, outbox
manage.py
docs/
    adr/         architecture decision records
tests/
```

Each domain module keeps the same shape: `models.py` holds structure and invariants,
`services.py` holds operations that change state, `selectors.py` holds read queries, and
views, forms and serializers stay thin. The storefront and the REST API are two clients
of the same services — neither reimplements a rule the other already has.

`docs/CONVENTIONS.md` describes the conventions every change follows.

## Design decisions

The reasoning behind the choices that shape the codebase is recorded in `docs/adr/`.
Three of them are worth knowing before reading the code:

**The cart lives in the database, not in the session.** The session holds only a token
pointing at it. A cart kept inside the session does not survive a change of device and
leaves nothing to analyse or recover.

**Stock is an append-only ledger of movements, not a counter.** Reading an integer and
writing it back sells the last unit twice under concurrent checkouts, and gives no way
to explain a wrong number afterwards. Every operation that changes stock locks the row
first.

**Side effects go through a transactional outbox.** Confirmation mail and payment
notifications are written to a table inside the same transaction as the business change,
then published by a dispatcher. If the transaction rolls back no message is sent; if it
commits the message is delivered even if the broker was briefly unavailable.
