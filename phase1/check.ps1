param([switch]$Quick)
$ErrorActionPreference = 'Stop'
function Invoke-DiiCheck {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command $Arguments failed ($LASTEXITCODE)" }
}
$previousPath = $env:PATH
$stats = $env:DBT_SEND_ANONYMOUS_USAGE_STATS
$updates = $env:DBT_DISABLE_VERSION_CHECK
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $env:DBT_SEND_ANONYMOUS_USAGE_STATS = 'false'
    $env:DBT_DISABLE_VERSION_CHECK = 'true'
    $driver = Join-Path $HOME 'AppData/Local/com.getdbt/adbc/x86_64-pc-windows-msvc/adbc_driver_duckdb-1.5.4.dll'
    if (Test-Path -LiteralPath $driver) {
        $bin = New-Item -ItemType Directory -Force .venv/dii-driver
        Copy-Item -LiteralPath $driver -Destination "$($bin.FullName)/duckdb.dll" -Force
        $env:PATH = "$($bin.FullName);$previousPath"
    }
    Invoke-DiiCheck uv @('sync','--locked','--inexact','--python','3.12')
    Invoke-DiiCheck uv @('sync','--project','phase1','--locked','--python','3.12')
    Invoke-DiiCheck uv @('pip','install','--python','.venv/Scripts/python.exe','--require-hashes','-r','phase1/requirements.txt')
    if (!$Quick) {
        $scratch = ".pytest_cache/p" + [guid]::NewGuid().ToString("N").Substring(0,10)
        New-Item -ItemType Directory -Force .pytest_cache | Out-Null
        Invoke-DiiCheck uv @('run','--no-sync','pytest','-q',"--basetemp=$scratch")
        Invoke-DiiCheck uv @('run','--no-sync','python','benchmarks/report.py')
        Invoke-DiiCheck node @('--check','viewer/app.js')
        Invoke-DiiCheck node @('--check','viewer/data.js')
    }
    Invoke-DiiCheck .venv/Scripts/python.exe @('-B','phase1/verify_case_004.py','.')
    Invoke-DiiCheck .venv/Scripts/python.exe @('-B','phase1/shop_replay.py')
    Invoke-DiiCheck .venv/Scripts/python.exe @('-B','phase1/contract_attribution.py','demo/case_004','--lock','phase1/projects/case_004.lock.json','--summary')
    Push-Location phase1
    try { Invoke-DiiCheck .venv/Scripts/python.exe @('-B','-m','unittest','discover','-s','tests','-v') } finally { Pop-Location }
} finally {
    $env:PATH = $previousPath
    $env:DBT_SEND_ANONYMOUS_USAGE_STATS = $stats
    $env:DBT_DISABLE_VERSION_CHECK = $updates
    Pop-Location
}
