"""Production settings: HTTPS enforced, Sentry enabled, the placeholder secret refused."""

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

# Nothing about the database is configured here any more. PgBouncer owns pooling now
# (deploy/base/pgbouncer-deployment.yaml), and the psycopg pool that used to stand in
# for it is gone: a per-process pool behind a pooler multiplies server connections
# instead of reducing them, which is the opposite of why PgBouncer is in front. What
# base.py sets -- prepare_threshold, DISABLE_SERVER_SIDE_CURSORS, CONN_MAX_AGE from
# the environment -- is what production runs, unchanged, and is what the suite runs
# against too.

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
