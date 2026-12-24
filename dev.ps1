#!/usr/bin/env pwsh
# Build the web frontend, then start the API server from the install YAML.
# Pass --config <path> or set PDA_CONFIG_FILE to select another config file.
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ServerArgs
)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $root
try {
    npm --prefix apps/web run build
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }

    uv run --locked python -m pda_api.server @ServerArgs
    $code = $LASTEXITCODE
}
finally {
    Pop-Location
}
exit $code
