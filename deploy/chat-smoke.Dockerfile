FROM node:26-bookworm-slim AS web
WORKDIR /build
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM python:3.15.3-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY apps/api/ apps/api/
COPY apps/worker/ apps/worker/
COPY packages/ packages/
RUN uv sync --locked --no-dev --no-editable --no-python-downloads \
    && mkdir /state && chown 10001:10001 /state
COPY migrations/ /app/migrations/
COPY tests/chat_fixture.py /app/chat_fixture.py
COPY --from=web /build/dist /app/web
ENV PATH="/app/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
