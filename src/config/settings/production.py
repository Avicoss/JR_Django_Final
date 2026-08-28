"""Production settings: pooled database connections, HTTPS enforced, Sentry enabled."""

import sentry_sdk
from django.core.exceptions import ImproperlyConfigured
from sentry_sdk.integrations.django import DjangoIntegration

from .base import *  # noqa: F403

# docker-compose falls back to .env.example so that a fresh clone starts without setup.
# That convenience must never reach production, so the example key is refused outright.
EXAMPLE_SECRET_KEY = "replace-me-with-a-50-character-random-string"
if SECRET_KEY == EXAMPLE_SECRET_KEY:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY still holds the placeholder from .env.example. "
        "Generate a unique key for this deployment before starting the application."
    )

# A pool is per-process, so persistent connections must be off or they fight each other.
# TODO(infra-pgbouncer): drop this pool when PgBouncer lands in task 8.3 -- two pooling
# layers multiply the connection count. PgBouncer in transaction mode also requires
# psycopg to run with prepare_threshold=None, or server-side prepared statements break
# on reused connections.
DATABASES["default"]["CONN_MAX_AGE"] = 0
DATABASES["default"]["OPTIONS"] = {
    "pool": {
        "min_size": env.int("DJANGO_DB_POOL_MIN", default=2),
        "max_size": env.int("DJANGO_DB_POOL_MAX", default=10),
    },
}

SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

SENTRY_DSN = env("SENTRY_DSN", default="")
if SENTRY_DSN:
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        environment=env("SENTRY_ENVIRONMENT", default="production"),
        traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.1),
        send_default_pii=False,
    )
