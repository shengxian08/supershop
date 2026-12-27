[CmdletBinding()]
param([ValidateRange(1024, 65535)][int]$Port = 8002)

. (Join-Path $PSScriptRoot 'portfolio_demo_common.ps1')
$previous = @{}
try {
    if (([string]$env:APP_ENV).Trim().ToLowerInvariant() -eq 'production' -or
        ([string]$env:ECOMMERCE_AGENT_ENVIRONMENT).Trim().ToLowerInvariant() -eq 'production') {
        throw 'Portfolio Demo refuses production environment.'
    }
    $context = Get-PortfolioDemoContext
    if (-not (Test-Path -LiteralPath $context.EnvFile)) {
        New-Item -ItemType Directory -Path $context.StateDir -Force | Out-Null
        $password = [Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
        $sessionKey = [Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
        @(
            "PORTFOLIO_POSTGRES_PASSWORD=$password"
            "PORTFOLIO_DEMO_SESSION_KEY=$sessionKey"
            "PORTFOLIO_DEMO_WORKSPACE_ID=$($context.Identity)"
            "PORTFOLIO_DEMO_PORT=$Port"
        ) | Set-Content -LiteralPath $context.EnvFile -Encoding ascii
    }
    $portLine = @(Get-Content -LiteralPath $context.EnvFile | Where-Object {
        $_ -like 'PORTFOLIO_DEMO_PORT=*'
    })
    if ($portLine.Count -ne 1 -or $portLine[0] -notmatch '^PORTFOLIO_DEMO_PORT=([0-9]{4,5})$' -or
        [int]$Matches[1] -ne $Port) {
        throw 'Existing Portfolio Demo uses a different port; stop and clean it first.'
    }
    $previous = Set-PortfolioEnvironment $context
    Assert-PortfolioOwnership $context
    $compose = Get-PortfolioComposeArguments $context
    Invoke-PortfolioDocker ($compose + @('config', '--quiet')) | Out-Null
    Write-Host 'Building and starting the isolated Portfolio Demo...'
    & docker build --target portfolio-demo -t enterprise-ecommerce-agent:portfolio-demo $context.Root
    if ($LASTEXITCODE -ne 0) { throw 'Portfolio Demo image build failed.' }
    # Explicitly refresh every image-backed service, including stopped one-shot jobs.
    & docker @compose up --no-build --force-recreate -d portfolio-migrate portfolio-seed portfolio-app
    if ($LASTEXITCODE -ne 0) { throw 'Portfolio Demo startup failed.' }
    $url = "http://127.0.0.1:$Port"
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    $ready = $false
    do {
        try {
            $ready = @('/health/live', '/health/ready', '/demo/meta') | ForEach-Object {
                (Invoke-WebRequest -Uri "$url$_" -UseBasicParsing -TimeoutSec 3).StatusCode
            } | Where-Object { $_ -ne 200 } | Measure-Object | Select-Object -ExpandProperty Count
            $ready = $ready -eq 0
        } catch { $ready = $false }
        if (-not $ready) { Start-Sleep -Milliseconds 500 }
    } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
    if (-not $ready) { throw 'Portfolio Demo did not become ready.' }
    Write-Host "Portfolio Demo ready: $url/demo"
    Write-Host "Customer login: $url/demo (linxiao / demo2026)"
    Write-Host "Merchant login: $url/demo?role=merchant (zhouning / demo2026)"
    if (([string]$env:PORTFOLIO_MODEL_PROVIDER).Trim().ToLowerInvariant() -eq 'deepseek') {
        Write-Host 'Agent model: DeepSeek Flash (real API calls may incur charges).'
    } else {
        Write-Host 'External calls are disabled or simulated.'
    }
    Write-Host 'Stop and clean: ./scripts/stop_portfolio_demo.ps1'
} catch {
    Write-Error 'Portfolio Demo startup failed. Existing Demo data was preserved for diagnosis.' -ErrorAction Continue
    exit 1
} finally { Restore-PortfolioEnvironment $previous }
