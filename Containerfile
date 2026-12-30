# syntax=docker/dockerfile:1

# PDA runtime image (API server + web client + worker entrypoints).
# Supported target platforms:
#   linux/amd64, linux/arm64, linux/arm/v7 (arm32), linux/386 (x86)

ARG PYTHON_VERSION=3.15.3
ARG NODE_VERSION=26
ARG UV_VERSION=0.14.0
ARG RUSTUP_VERSION=1.29.4
ARG RUST_VERSION=1.101.0
# sha256 of rustup-init (rustup 1.29.4) for the 32-bit targets
ARG RUSTUP_INIT_SHA256_I686=09a2d27c8ff885f355a83bf66cd1a40954db00515a6951dc47fae9512a3f9f78
ARG RUSTUP_INIT_SHA256_ARMV7=b36e6cef201ba6415b5297efa92ad8eac704a9ce20a3e976ee233bb03b88018b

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
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
ARG TARGETARCH
ARG TARGETVARIANT
ARG UV_VERSION
ARG RUSTUP_VERSION
ARG RUST_VERSION
ARG RUSTUP_INIT_SHA256_I686
ARG RUSTUP_INIT_SHA256_ARMV7

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON=/usr/local/bin/python3.15 \
    RUSTUP_HOME=/usr/local/rustup \
    CARGO_HOME=/usr/local/cargo \
    PATH=/usr/local/cargo/bin:/usr/local/bin:${PATH}

# build-essential, libffi-dev, libssl-dev, pkg-config and patchelf cover the
# source builds required on 32-bit platforms (cffi, asyncpg, greenlet, caio,
# markupsafe, sqlalchemy and cryptography).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libffi-dev \
        libssl-dev \
        patchelf \
        pkg-config \
    && rm -rf /var/lib/apt/lists/*

# Install the uv binary for the target architecture and verify its checksum.
RUN set -eux; \
    case "${TARGETARCH}${TARGETVARIANT}" in \
        amd64) uv_arch="x86_64-unknown-linux-gnu" ;; \
        arm64) uv_arch="aarch64-unknown-linux-gnu" ;; \
        armv7) uv_arch="armv7-unknown-linux-gnueabihf" ;; \
        386) uv_arch="i686-unknown-linux-gnu" ;; \
        *) echo "unsupported target platform: ${TARGETARCH}${TARGETVARIANT}" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}"; \
    curl -fsSL -o "/tmp/uv-${uv_arch}.tar.gz" "${base}/uv-${uv_arch}.tar.gz"; \
    curl -fsSL -o "/tmp/uv-${uv_arch}.tar.gz.sha256" "${base}/uv-${uv_arch}.tar.gz.sha256"; \
    (cd /tmp && sha256sum -c "uv-${uv_arch}.tar.gz.sha256"); \
    tar -xzf "/tmp/uv-${uv_arch}.tar.gz" -C /usr/local/bin --strip-components=1 \
        "uv-${uv_arch}/uv" "uv-${uv_arch}/uvx"; \
    rm -f "/tmp/uv-${uv_arch}.tar.gz" "/tmp/uv-${uv_arch}.tar.gz.sha256"; \
    uv --version

# cryptography 50 ships no i686 wheel and caio ships no wheel for either
# 32-bit target, so linux/386 and linux/arm/v7 compile those crates from
# source with Rust (cryptography MSRV 1.83). amd64/arm64 use published wheels.
RUN set -eux; \
    rustup_target=""; \
    rustup_sha=""; \
    case "${TARGETARCH}${TARGETVARIANT}" in \
        386) rustup_target="i686-unknown-linux-gnu"; rustup_sha="${RUSTUP_INIT_SHA256_I686}" ;; \
        armv7) rustup_target="armv7-unknown-linux-gnueabihf"; rustup_sha="${RUSTUP_INIT_SHA256_ARMV7}" ;; \
    esac; \
    if [ -n "${rustup_target}" ]; then \
        curl -fsSL -o /tmp/rustup-init \
            "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/${rustup_target}/rustup-init"; \
        echo "${rustup_sha}  /tmp/rustup-init" | sha256sum -c -; \
        chmod +x /tmp/rustup-init; \
        /tmp/rustup-init -y --profile minimal \
            --default-toolchain "${RUST_VERSION}" --no-modify-path; \
        rm -f /tmp/rustup-init; \
        rustc --version; \
        cargo --version; \
    fi

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY apps/api/ apps/api/
COPY apps/worker/ apps/worker/
COPY packages/ packages/

# Editable workspace installs keep pda_api.server's repository-root paths
# (/app/migrations, /app/apps/web/dist, /app/apps/web/public, /app/deploy)
# valid in the runtime stage.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/usr/local/cargo/registry \
    uv sync --locked --no-dev --no-python-downloads

# --- Runtime image ---
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PDA_CONFIG_FILE=/app/deploy/config.yaml

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY apps/api/ apps/api/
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

USER 10001:10001
VOLUME ["/app/deploy"]
# The server listens on the port of server.origin (default 9444) and binds
# 0.0.0.0 for non-localhost origins, 127.0.0.1 for localhost origins.
EXPOSE 9444
CMD ["python", "-m", "pda_api.server"]
