"""Development settings: mail goes to Mailpit, static files are served unhashed."""

from .base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["*"]

# Hashed static file names require a collectstatic run, which development does not do.
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

AXES_ENABLED = False
