[CmdletBinding()]
param([ValidateRange(1024, 65535)][int]$Port = 8002)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'portfolio_demo_common.ps1')
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$started = $false
$previous = @{}
$hadPreviousBaseUrl = Test-Path Env:PORTFOLIO_BASE_URL
$previousBaseUrl = $env:PORTFOLIO_BASE_URL
try {
    & (Join-Path $PSScriptRoot 'stop_portfolio_demo.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Pre-verification cleanup failed.' }
    & (Join-Path $PSScriptRoot 'start_portfolio_demo.ps1') -Port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Clean Portfolio Demo startup failed.' }
    $started = $true
    $env:PORTFOLIO_BASE_URL = "http://127.0.0.1:$Port"

    Push-Location (Join-Path $root 'frontend')
    try { & npm run test:portfolio; if ($LASTEXITCODE -ne 0) { throw 'Three-loop browser verification failed.' } }
    finally { Pop-Location }

    $context = Get-PortfolioDemoContext
    $previous = Set-PortfolioEnvironment $context
    $compose = Get-PortfolioComposeArguments $context
    & docker @compose restart portfolio-app
    if ($LASTEXITCODE -ne 0) { throw 'Application restart failed.' }
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    do {
        try { $ready = (Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health/ready" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 }
        catch { $ready = $false }
        if (-not $ready) { Start-Sleep -Milliseconds 500 }
    } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
    if (-not $ready) { throw 'Application did not recover after restart.' }

    Push-Location (Join-Path $root 'frontend')
    try { & npm run test:portfolio:recovery; if ($LASTEXITCODE -ne 0) { throw 'Restart recovery verification failed.' } }
    finally { Pop-Location }
    Write-Host 'Portfolio Demo acceptance passed: clean build, migration, seed, three loops, restart recovery.'
} finally {
    if ($previous.Count -gt 0) { Restore-PortfolioEnvironment $previous }
    if ($hadPreviousBaseUrl) { $env:PORTFOLIO_BASE_URL = $previousBaseUrl }
    else { Remove-Item Env:PORTFOLIO_BASE_URL -ErrorAction SilentlyContinue }
    if ($started) { & (Join-Path $PSScriptRoot 'stop_portfolio_demo.ps1') }
}
