"""Settings for the test suite. Defaults are supplied here so that no .env is needed."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-used-outside-tests")
os.environ.setdefault("DATABASE_URL", "postgres://shop:shop@localhost:5432/shop")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")
os.environ.setdefault("AWS_STORAGE_BUCKET_NAME", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("EMAIL_HOST", "localhost")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "test-webhook-secret-not-used-outside-tests")

from .base import *  # noqa: E402, F403

DEBUG = False
ALLOWED_HOSTS = ["testserver"]

# The suite must not reach Redis, the mail server or object storage.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "sessions": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
}
SESSION_ENGINE = "django.contrib.sessions.backends.db"
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# Nothing is collected into STATIC_ROOT for a test run, so whitenoise has nothing to serve.
MIDDLEWARE = [entry for entry in MIDDLEWARE if "whitenoise" not in entry]

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CELERY_TASK_ALWAYS_EAGER = True
AXES_ENABLED = False
