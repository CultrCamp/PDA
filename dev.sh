#!/usr/bin/env bash
# Build the web frontend, then start the API server from the install YAML.
# Pass --config <path> or set PDA_CONFIG_FILE to select another config file.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"

npm --prefix apps/web run build
exec uv run --locked python -m pda_api.server "$@"
