#!/usr/bin/env bash
# Build the web frontend, then start the API server in debug mode (PDA_DEBUG=1).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"

npm --prefix apps/web run build
PDA_DEBUG=1 exec uv run --locked python -m pda_api.server
