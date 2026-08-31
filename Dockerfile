FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev


FROM builder AS dev-builder

RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen


# Compiles the .po catalogues and collects static assets, both at build time, so that
# starting the runtime image is only ever starting gunicorn. The .po files are the
# source of truth and the compiled .mo files are not in the repository, so every image
# builds them itself; this stage is discarded afterwards and only its output -- the
# compiled catalogues and the collected static files -- reaches the runtime stage.
FROM builder AS assets

# msgfmt only. Nothing else this stage or the runtime image does needs the rest of
# the gettext package.
RUN apt-get update \
    && apt-get install --no-install-recommends -y gettext \
    && rm -rf /var/lib/apt/lists/*

ENV PATH=/opt/venv/bin:$PATH

WORKDIR /app
COPY . .

# compilemessages only imports django.conf.settings when DJANGO_SETTINGS_MODULE is
# already set (see django.core.management.commands.compilemessages), so run before
# that variable exists here and it never touches the database, cache or bucket this
# build has none of.
RUN django-admin compilemessages

# collectstatic imports the full settings module, which evaluates every value in it on
# import whether or not this command reads them -- the S3 credentials STORAGES
# ["default"] takes from the environment and the SECRET_KEY production.py refuses as a
# placeholder among them. These values exist to satisfy that import, are obviously not
# real, and never leave this stage: the runtime image below receives only the static
# files this command writes, not the environment it ran in.
ENV DJANGO_SETTINGS_MODULE=config.settings.production \
    DJANGO_SECRET_KEY=image-build-collectstatic-placeholder-not-a-real-secret \
    DATABASE_URL=postgres://build:build@build-time-placeholder/build \
    REDIS_URL=redis://build-time-placeholder \
    AWS_STORAGE_BUCKET_NAME=build-time-placeholder \
    AWS_ACCESS_KEY_ID=build-time-placeholder \
    AWS_SECRET_ACCESS_KEY=build-time-placeholder \
    EMAIL_HOST=build-time-placeholder \
    PAYMENT_WEBHOOK_SECRET=build-time-placeholder
RUN python manage.py collectstatic --noinput


FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PATH=/opt/venv/bin:$PATH

# This is the artifact that gets deployed, so it defaults to the settings that get
# deployed. wsgi.py, asgi.py, celery.py and manage.py all fall back to
# config.settings.local when the variable is absent -- DEBUG on, every throttle and
# axes off, no HTTPS enforcement, the placeholder secret key accepted -- which is the
# wrong direction for a container nobody remembered to configure to fail in. The dev
# stage below, and the compose service that builds it, set config.settings.local back
# explicitly: development is now the configuration asked for, not the one left behind.
ENV DJANGO_SETTINGS_MODULE=config.settings.production

RUN useradd --create-home --uid 1000 app

COPY --from=builder --chown=app:app /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app . .
# The catalogues compiled and the static files collected in the assets stage above,
# replacing the source-only src/locale this copied and adding staticfiles, which
# nothing before this point produces.
COPY --from=assets --chown=app:app /app/src/locale ./src/locale
COPY --from=assets --chown=app:app /app/staticfiles ./staticfiles

USER app

EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]


# Adds the test and lint toolchain so that the compose stack can run them in place.
FROM runtime AS dev

USER root

# The bind mount in docker-compose.yml puts the developer's own working tree over this
# image's copy of it, .mo files included, so compilemessages runs again at container
# start (see the compose command) and this stage needs msgfmt for that, even though
# runtime -- which nothing bind-mounts over -- no longer carries it.
RUN apt-get update \
    && apt-get install --no-install-recommends -y gettext \
    && rm -rf /var/lib/apt/lists/*

COPY --from=dev-builder --chown=app:app /opt/venv /opt/venv
USER app
