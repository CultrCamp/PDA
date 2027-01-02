# syntax=docker/dockerfile:1

# PDA runtime image (API server + web client + worker entrypoints).
# Supported target platforms: linux/amd64, linux/arm64

ARG PYTHON_VERSION=3.15.3
ARG NODE_VERSION=26
ARG UV_VERSION=0.14.0

# --- Web client: static assets are architecture-independent ---
FROM --platform=$BUILDPLATFORM node:${NODE_VERSION}-bookworm-slim AS web
WORKDIR /build
COPY packages/live2d-adapter/package.json packages/live2d-adapter/package-lock.json packages/live2d-adapter/
RUN npm --prefix packages/live2d-adapter ci
COPY apps/web/package.json apps/web/package-lock.json apps/web/
RUN npm --prefix apps/web ci
COPY packages/live2d-adapter/ packages/live2d-adapter/
COPY apps/web/ apps/web/
RUN npm --prefix apps/web run build

# --- Python environment ---
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON=/usr/local/bin/python3.15

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY apps/api/ apps/api/
COPY apps/watchdog/ apps/watchdog/
COPY apps/worker/ apps/worker/
COPY packages/ packages/

# Editable workspace installs keep pda_api.server's repository-root paths
# (/app/migrations, /app/apps/web/dist, /app/apps/web/public, /app/deploy)
# valid in the runtime stage.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-python-downloads

# --- Runtime image ---
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PDA_CONFIG_FILE=/app/deploy/config.yaml \
    PORT=9444

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY apps/api/ apps/api/
COPY apps/watchdog/ apps/watchdog/
COPY apps/worker/ apps/worker/
COPY packages/ packages/
COPY migrations/ migrations/
COPY apps/web/public/ apps/web/public/
COPY --from=web /build/apps/web/dist /app/apps/web/dist

# Config YAML, key rings, local TLS material, logs and schedule data default
# to paths under /app/deploy (see README). Keep this directory writable by the
# service user and mount a volume here for persistence.
RUN mkdir -p /app/deploy \
    && chown 10001:10001 /app/deploy

# Short commit hash of the source checkout at image build time, used by the
# debug build banner. Keep it after the COPY layers so a new commit does not
# invalidate the cached application layers.
ARG git_hash=""
ENV git_hash=${git_hash}

USER 10001:10001
VOLUME ["/app/deploy"]
# The server listens on the port in PORT (default 9444). The image passes
# --host 0.0.0.0 so published ports reach the server for any origin.
EXPOSE 9444
CMD ["sh", "-c", "exec python -m pda_api.server --host 0.0.0.0 --port \"${PORT}\""]
