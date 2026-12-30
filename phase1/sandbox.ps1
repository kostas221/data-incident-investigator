param(
    [ValidateSet('shop','invoices-b01')][string]$Preset = 'shop',
    [switch]$Build
)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    if ($Build) {
        docker build --file phase1/remediation.Dockerfile --tag dii-remediation:local .
        if ($LASTEXITCODE) { throw 'Could not build validation image' }
    }
    docker run --rm --pull=never --network=none --read-only --user=65534:65534 --cap-drop=ALL --security-opt=no-new-privileges --cpus=2 --memory=2g --memory-swap=2g --pids-limit=256 --tmpfs=/tmp:rw,nosuid,nodev,size=768m,mode=1777 dii-remediation:local $Preset
    if ($LASTEXITCODE) { throw 'Isolated validation failed' }
} finally {
    Pop-Location
}
