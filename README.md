# KLEV

An online fishing tackle shop for the Ukrainian market, built on Django: a
server-rendered storefront for customers, a REST API for external clients, and a
PostgreSQL-backed domain layer shared by both. The storefront speaks Ukrainian, Russian
and English; prices are in hryvnia.

## What it does

**Catalogue.** A category tree, products with several sellable variants each, full-text
search in three languages with a trigram fallback for misspellings, filtering by price,
brand and availability, four sort orders, and pagination. Sitemaps, canonical addresses,
`hreflang` alternates and Product/Offer markup.

**Buying.** A cart that survives signing in, stock checked at every step, a checkout that
places one order however many times it is submitted, delivery methods priced through a
provider port, payment through a provider port with signed webhooks, and cancellation
that returns both the money and the goods to the shelf.

**Stock.** An append-only ledger: the level is what the movements add up to, reservations
are taken under a row lock, and the database refuses to promise more than the shelf holds.

**Accounts.** Registration, sign-in, password reset, order history, profile, an address
book, and reviews that only a customer who received the product can write.

**Discounts.** Percentage or fixed-amount codes with a validity window, a total and a
per-customer limit, and a minimum order value; a use is released when an order is
cancelled.

**Recovery.** Mail to a customer who left a full cart, in the language they were browsing
in, with one-click opt-out.

**API.** JSON Web Tokens with rotation and a blacklist, products, cart, orders and
reviews, permissions scoped to the caller's own data, rate limits, and an OpenAPI
document with a Swagger page.

**Admin.** Catalogue and order management, a sales report computed by aggregation,
receiving goods and stocktaking through the ledger, review moderation, and three staff
roles created by a migration.

**Operations.** A production image that refuses to start misconfigured, Kubernetes
manifests, a delivery pipeline, PgBouncer, and a nightly backup with a restore drill that
proves the dump is a database.

1148 tests, 99 percent coverage of production code, with the build failing below 95.

## Stack

Python 3.13 · Django 5.2 LTS · Django REST Framework · PostgreSQL 17 with psycopg 3 ·
Redis for cache and sessions · PgBouncer in transaction mode in front of the database
· Celery with a transactional outbox · HTMX and Alpine.js
on the storefront · MinIO for object storage · Docker Compose for local development.

Dependencies are managed with `uv` and locked in `uv.lock`. Linting and formatting run
through `ruff`, type checking through `mypy` in strict mode, tests through `pytest`.

## Running it

Docker and Docker Compose are the only prerequisites.

```
docker compose up
```

That starts the application, PostgreSQL, PgBouncer, Redis, a Celery worker, the Celery
beat scheduler, MinIO for object storage and Mailpit for outgoing mail. Migrations are
applied and the translation catalogues compiled on every boot, so a fresh clone needs no
manual step.

Every process reaches PostgreSQL through PgBouncer, in transaction mode, locally exactly
as in production. That is not a performance setting: transaction pooling changes what a
database connection promises between transactions, and the application's settings are
written against the changed promise. Running it anywhere else would leave that untested.
See `docs/adr/0015-pgbouncer-in-transaction-mode.md`.

| Service | Address |
|---|---|
| Storefront | http://localhost:8000 |
| Admin | http://localhost:8000/admin/ |
| API documentation | http://localhost:8000/api/docs/ |
| API schema | http://localhost:8000/api/schema/ |
| Mailpit — captured mail | http://localhost:8025 |
| MinIO console | http://localhost:9001 |
| PostgreSQL, through PgBouncer | localhost:56432 |
| PostgreSQL, directly | localhost:55432 |
| Redis | localhost:56379 |

The database and Redis are published on non-default ports so they do not collide with a
local installation. Both database ports lead to the same PostgreSQL; 56432 is the one the
application uses, and 55432 is there for the one thing a transaction pooler cannot carry
-- `CREATE DATABASE`, which cannot run inside a transaction.

PgBouncer's own admin console answers the questions worth asking of a pooler:

```
docker compose exec pgbouncer psql -c 'SHOW POOLS'
docker compose exec pgbouncer psql -c 'SHOW STATS'
```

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

make restore-drill
                 dump the development database, restore it into a scratch one,
                 and prove the two are the same database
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

The test suite runs against PostgreSQL through PgBouncer, so it needs the stack up.
Coverage is reported by `pytest-cov` and the run fails below 95 percent.

Each run drops the previous run's test database and builds a new one. Django does that
itself normally, but its teardown `DROP DATABASE` cannot work behind a pooler holding
server connections to that database, so the drop is done at the start of the run instead,
with `FORCE`, by `src/conftest.py`. Nothing is carried over between runs -- several tests use
`transaction=True`, which truncates every table including the staff roles a data migration
writes. The same six checks run in GitHub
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
scripts/             operational scripts run against the Compose stack
deploy/              Kubernetes manifests, as a kustomize base and one overlay
```

Each domain module keeps the same shape: `models.py` holds structure and invariants,
`services.py` holds operations that change state, `selectors.py` holds read queries, and
views, forms and serializers stay thin. The storefront and the REST API are two clients
of the same services — neither reimplements a rule the other already has.

## Design decisions

`docs/adr/` holds seventeen architecture decision records. Each states the problem, the
decision and what it costs, so that a decision can be argued with on its reasons rather
than rediscovered from the code. Read the record before changing what it settles.

Five are worth knowing before reading the code:

**The cart lives in the database, not in the session** (ADR 0002). The session holds
only a token pointing at it.

**Stock is an append-only ledger of movements, not a counter** (ADR 0003). Reading an
integer and writing it back sells the last unit twice under concurrent checkouts, and
gives no way to explain a wrong number afterwards. Every operation that changes stock
locks the row first.

**The database is reached through PgBouncer in transaction mode** (ADR 0015). Server-side
prepared statements and server-side cursors are both off, in `base.py` and therefore
everywhere, because neither survives a connection handed to a different transaction. Row
locking is unaffected: a transaction is never split across server connections, so
`select_for_update()` inside `transaction.atomic()` means what it has always meant.

**Side effects go through a transactional outbox** (ADR 0004). Confirmation mail and
payment notifications are written to a table inside the same transaction as the business
change, then published by a dispatcher. If the transaction rolls back no message is
sent; if it commits the message is delivered even if the broker was briefly unavailable.

**Schema changes are split into expand and contract** (ADR 0017). A rolling update serves
the old code and the new code against one schema at the same time, so a migration that
drops a column or requires a new one breaks the release that is currently running rather
than the next one. `tests/test_migration_safety.py` refuses the migrations it can
recognise.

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

## Deploying

`deploy/` holds the Kubernetes manifests for the three application processes --
gunicorn (`web`), the Celery worker (`worker`) and the Celery beat scheduler
(`beat`) -- plus the PgBouncer they reach PostgreSQL through, a migration Job, config,
secrets, an HPA for `web` and `worker`, and a PodDisruptionBudget for all three.
PostgreSQL, Redis and object storage are not deployed by anything here: they are
managed services or existing cluster infrastructure, reached through `DATABASE_URL`,
`REDIS_URL` and the `AWS_S3_*` variables in `deploy/base/configmap.yaml` and
`deploy/base/secret.yaml`.

PgBouncer is the one piece of infrastructure that does ship with the application, because
what it promises a transaction is something the application's settings are written
against. `DATABASE_URL` names its Service; the PostgreSQL instance is named once, in
`deploy/base/pgbouncer-configmap.yaml`, and no application pod is told where it is.

It is organised as a kustomize base plus one overlay:

```
deploy/
    base/                the full set of resources, with placeholder image,
                          hostname and secret values
    overlays/
        production/       patches the image reference, the namespace and the
                          public hostname onto the base
```

Render either one with the kustomize built into `kubectl`:

```
kubectl kustomize deploy/base
kubectl kustomize deploy/overlays/production
```

Applying it is three steps, not one, and the order is the point. The migration has
to finish before any pod serves against the schema it produces, and plain kustomize
has no way to sequence a Job ahead of a rollout on its own:

```
kubectl apply -k deploy/overlays/production -l app.kubernetes.io/name=migrate
kubectl wait --for=condition=complete job/migrate --timeout=300s -n klev-production
kubectl apply -k deploy/overlays/production
```

The `deploy` job in `.github/workflows/ci.yml` runs that same sequence after a push
to `main`. It reads the cluster's kubeconfig from a repository secret named
`KUBE_CONFIG_PRODUCTION`, base64-encoded; with the secret absent the job says in its
log why it did nothing and succeeds, so a fork or a clone without a cluster is not a
red pipeline. Adding that secret is the only step needed to turn the rollout on.

A Job is immutable once created, so a second rollout needs
`kubectl delete job migrate --ignore-not-found -n klev-production` before the first line.

The migration Job is the one workload that does not reach PostgreSQL through PgBouncer.
It connects to the instance directly, with `PGOPTIONS=-c lock_timeout=5s`, because
transaction pooling does not carry state a session sets outside a transaction (ADR 0015)
and PgBouncer refuses `PGOPTIONS` at connection time outright. The nightly backup
connects the same way, for the same reason. `deploy/base/migrate-job.yaml` and
`deploy/base/secret.yaml` say so at the point of use.

### When a migration fails

`backoffLimit: 0`, so a failed migration Job stops and stays stopped. The rollout stops
with it: the Job reaches `Failed` rather than `Complete`, `kubectl wait` spends its whole
300-second timeout waiting for a condition that will not arrive and then exits non-zero,
the second `kubectl apply` never runs, and no new pod starts. The shop keeps serving on
the previous release. Those five wasted minutes are the price of `kubectl wait` having no
way to wait on either of two conditions.

What that leaves is knowable. Django wraps each migration in a transaction on PostgreSQL
and no migration in this repository sets `atomic = False`, so the migration that failed
rolled back whole and every migration ahead of it in the run is committed. The schema is
part-way to the new one, and the old code can serve against it, because everything
applied so far was an expand step (ADR 0017).

```
kubectl logs job/migrate -n klev-production
kubectl exec deploy/web -n klev-production -- python manage.py showmigrations
```

The logs name the migration that failed and the error. `showmigrations` says where the
schema actually stopped. Fix the migration, publish a new image, and run the rollout
again -- after `kubectl delete job migrate`, because a Job is immutable. Do not roll the
image back on its own: the applied half of the migration stays applied, and rolling back
to a release that predates it is the case ADR 0017 exists to prevent.

If the failure was a lock timeout the migration itself is fine; something else was
holding the table. Find it before re-running, or the second attempt fails the same way:

```
kubectl exec deploy/web -n klev-production -- python manage.py dbshell -- \
  -c "SELECT pid, state, wait_event_type, left(query, 80) FROM pg_stat_activity \
      WHERE state <> 'idle' ORDER BY xact_start"
```

### Backups and restoring

`deploy/base/backup-cronjob.yaml` writes a nightly `pg_dump --format=custom --create` to
object storage -- its own bucket, with its own credential, never the media bucket, which
browsers read without a signature. The manifest carries the reasoning; ADR 0016 carries
the decision and what the dump does and does not contain.

Dumps are kept for **thirty days**, as an object lifecycle rule on that bucket rather than
a delete step in the Job -- a job that deletes backups needs a credential that can delete
backups. Setting that rule, and deciding whether the bucket also refuses deletion outright,
is part of creating the bucket; nothing in `deploy/` can do it.

A restore is three things and not one, and a recovery that does only the first looks
successful:

1. **The database.** Create the application role if the instance is new -- `pg_dump` of
   one database does not contain cluster-level roles, and every `ALTER ... OWNER` in the
   archive fails without it. Then `pg_restore --dbname=... --exit-on-error`. Without
   `--exit-on-error`, `pg_restore` reports errors and carries on, and a database missing
   a constraint restores "successfully". Never `--disable-triggers`: it would load the
   stock ledger with its append-only guard switched off.
2. **Object storage.** Product photographs are not in the dump; the rows carry their
   keys. A restored database beside an empty bucket is a catalogue of broken images.
3. **Redis.** Sessions live there, and an anonymous cart is found through a token held in
   one (ADR 0002). A database restored beside a lost Redis has carts nobody can reach.
   Nothing needs to be recovered, but customers are signed out and anonymous carts are
   gone, and that is worth knowing before the support mail arrives.

The restore is rehearsed rather than assumed. Against the Compose stack:

```
make restore-drill
```

`scripts/restore-drill.sh` dumps the development database with the same flags the CronJob
uses, restores it into a scratch database, and proves the two are the same database: the
schema compared byte for byte, row counts per table, the full-text vectors compared by
checksum, and the application answering over HTTP against the restored copy. It drops the
scratch database afterwards; `KEEP_SCRATCH=1 make restore-drill` keeps it.

The checksum is there because the search vectors are the one part of the data the dump
does not contain. They are generated columns, so PostgreSQL recomputes them as the rows
load -- which needs the `unaccent` extension, its rules file and `immutable_unaccent`
present and identical on the target. A restore onto a host whose `unaccent.rules` differ
passes every other check and quietly returns different search results.

`deploy/base/configmap.yaml` carries the connection-budget arithmetic behind the
replica counts and HPA limits, and the reasoning behind `DJANGO_TRUSTED_PROXY_COUNT`.
That budget now has two halves: connections into PgBouncer, which grow with the pod
count, and connections PgBouncer opens to PostgreSQL, which do not.
`deploy/base/migrate-job.yaml` and `deploy/base/beat-deployment.yaml` carry the
reasoning for the migration Job's place in a rollout and for beat's single replica.
Read those comments before changing the numbers next to them.

**These manifests have not been applied to a cluster.** There is no Kubernetes
cluster in this project's development or CI environment, only `kubectl` itself, so
what has actually been checked is that both variants render (`kubectl kustomize`)
and are structurally well-formed Kubernetes objects with consistent
cross-references -- container `envFrom` naming a ConfigMap and Secret that exist,
Service and PodDisruptionBudget selectors matching an actual pod template, the HPAs
targeting a Deployment that exists, the Ingress backends naming a Service that
exists. `kubectl apply --dry-run=client` itself could not be run here: it performs
API discovery against a live server even in client-dry-run mode, and no server,
real or stand-in, is reachable in this environment -- confirmed by the same failure
against a single trivial ConfigMap. None of this establishes that a label selector
actually matches what the cluster's controllers expect, that a probe path answers
anything but 404, that the migrate Job completes, or that a node exists with room
for what the resource requests ask for. A cluster is where those get answered.

The backup CronJob has the same standing, and one part of it is worth naming separately:
nothing here has run `mc` against a real bucket, so the credential and endpoint keys in
`configmap.yaml` and `secret.yaml` are shaped by what `mc` documents rather than by a
successful upload. What has been exercised for real is the half that decides whether a
backup is worth anything -- the dump, the restore and the comparison -- because
`scripts/restore-drill.sh` runs those against the Compose stack, with the flags the
CronJob writes with, and it passes.
