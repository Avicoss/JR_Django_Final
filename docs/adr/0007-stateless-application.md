# 7. Stateless application, orchestration deferred

Status: accepted (2026-08-28)

## Context

The target deployment is horizontally scaled. Writing the manifests now would consume
several days without producing any user-visible behaviour, and the assignment requires
`docker compose up` to work on a clean machine regardless.

The expensive part of horizontal scaling is not the manifests. It is every assumption
about process-local state that gets baked into the code and is painful to remove later.

## Decision

The application is stateless from the first commit. Sessions and cache live in Redis,
media in object storage through `django-storages` — MinIO locally, S3-compatible in
production — background work runs in separate worker processes, and nothing is held in
memory between requests or written to the container filesystem.

Kubernetes manifests, autoscaling and PgBouncer are the final stage of the project.

## Consequences

Any pod can serve any request from day one, and moving to an orchestrator becomes
configuration rather than refactoring.

Local development gains two services, Redis and MinIO, that a simpler setup would not
need. In exchange, Compose runs the same topology as production, which makes
environment-specific surprises less likely.

Connection pooling has to be solved before scaling out: a dozen pods times several
workers will exhaust the PostgreSQL connection limit. PgBouncer in transaction mode is
part of the final stage; Django's own pool covers the gap until then.
