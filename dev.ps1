#!/usr/bin/env pwsh
# Build the web frontend, then start the API server in debug mode (PDA_DEBUG=1).
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $root
try {
    npm --prefix apps/web run build
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }

    $env:PDA_DEBUG = "1"
    uv run --locked python -m pda_api.server
    $code = $LASTEXITCODE
}
finally {
    Pop-Location
}
exit $code
