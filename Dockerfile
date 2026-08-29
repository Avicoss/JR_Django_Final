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


FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PATH=/opt/venv/bin:$PATH

# gettext, for manage.py compilemessages. The .po files are the source of truth and
# the compiled .mo files are not in the repository, so every environment builds them
# itself. TODO(infra-images): the runtime image compiles them at start-up through the
# compose command; a production image has to do it during the build (task 8.1).
RUN apt-get update \
    && apt-get install --no-install-recommends -y gettext \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app

COPY --from=builder --chown=app:app /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app . .

USER app

EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]


# Adds the test and lint toolchain so that the compose stack can run them in place.
FROM runtime AS dev

USER root
COPY --from=dev-builder --chown=app:app /opt/venv /opt/venv
USER app
