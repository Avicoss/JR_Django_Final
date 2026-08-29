"""Development settings: mail goes to Mailpit, static files are served unhashed."""

from .base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["*"]

# Hashed static file names require a collectstatic run, which development does not do.
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

# AWS_S3_CUSTOM_DOMAIN points the browser at the published MinIO port, because `minio`
# is a hostname only the compose network knows; Django keeps reaching the container by
# that name for uploads. The scheme has to come with it, since the default is https and
# MinIO here speaks plain HTTP. Production serves media over TLS and changes neither.
STORAGES["default"]["OPTIONS"]["url_protocol"] = "http:"

AXES_ENABLED = False
