[CmdletBinding()]
param(
    [ValidateSet('deterministic', 'openai')][string]$Provider = 'deterministic',
    [ValidateRange(1024, 65535)][int]$Port = 8002
)

. (Join-Path $PSScriptRoot 'demo_common.ps1')
$previousEnvironment = @{}
try {
    if (([string]$env:APP_ENV).Trim() -eq 'production' -or
        ([string]$env:ECOMMERCE_AGENT_ENVIRONMENT).Trim() -eq 'production') {
        throw 'Demo refuses production environment.'
    }
    if ($Provider -eq 'openai' -and ([string]::IsNullOrWhiteSpace($env:ECOMMERCE_AGENT_OPENAI_API_KEY) -or
        [string]::IsNullOrWhiteSpace($env:ECOMMERCE_AGENT_OPENAI_MODEL))) {
        throw 'OpenAI Demo requires server-side key and model environment variables.'
    }
    $context = Get-DemoContext
    if (-not (Test-Path -LiteralPath $context.EnvFile)) {
        New-Item -ItemType Directory -Path $context.StateDir -Force | Out-Null
        $password = [Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
        "POSTGRES_PASSWORD=$password" | Set-Content -LiteralPath $context.EnvFile -Encoding ascii
    }
    $credential = Get-Content -LiteralPath $context.EnvFile -Raw
    if ($credential.Trim() -notmatch '^POSTGRES_PASSWORD=([a-f0-9]{64})$') {
        throw 'Demo runtime credential file is invalid; it was not overwritten.'
    }
    $databasePassword = $Matches[1]
    $values = @{
        POSTGRES_PASSWORD = $databasePassword
        ECOMMERCE_DEMO_WORKSPACE_ID = $context.Identity
        ECOMMERCE_DEMO_PORT = [string]$Port
        ECOMMERCE_AGENT_DEMO_PROVIDER = $Provider
        ECOMMERCE_AGENT_ENVIRONMENT = 'demo'
        APP_ENV = 'demo'
    }
    if ($Provider -eq 'deterministic') {
        $values['ECOMMERCE_AGENT_OPENAI_API_KEY'] = $null
        $values['ECOMMERCE_AGENT_OPENAI_MODEL'] = $null
    }
    $previousEnvironment = Set-DemoProcessEnvironment -Values $values
    Assert-DemoOwnership -Context $context
    $compose = Get-DemoComposeArguments -Context $context -OpenAI:($Provider -eq 'openai')
    Invoke-DemoDocker -Arguments ($compose + @('config', '--quiet')) | Out-Null
    Write-Host 'Building the Demo image and starting its migrated, seeded database...'
    # Build once via the working build path. Compose v5 Bake fails to establish its
    # gRPC session in this Unicode workspace; no source relocation is necessary.
    & docker build --target demo -t enterprise-ecommerce-agent:phase2b-demo $context.Root
    if ($LASTEXITCODE -ne 0) { throw 'Demo image build failed.' }
    # Explicit target avoids starting the unrelated default/development database service.
    & docker @compose up --no-build -d app-demo
    if ($LASTEXITCODE -ne 0) { throw 'Demo startup failed; existing Demo data was retained.' }
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    $url = "http://127.0.0.1:$Port"
    $ready = $false
    do {
        try {
            $codes = @('/health/live', '/health/ready', '/') | ForEach-Object {
                (Invoke-WebRequest -Uri "$url$_" -UseBasicParsing -TimeoutSec 3).StatusCode
            }
            $ready = @($codes | Where-Object { $_ -ne 200 }).Count -eq 0 -and $codes.Count -eq 3
        } catch { $ready = $false }
        if (-not $ready) { Start-Sleep -Milliseconds 500 }
    } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
    if (-not $ready) { throw 'Demo did not become ready before the startup deadline; data was retained.' }
    Write-Host "Demo is ready: $url"
    Write-Host "Mode: $Provider. Local static identity; do not expose this Demo publicly."
    if ($Provider -eq 'deterministic') { Write-Host 'Offline deterministic decisions do not measure real-model quality.' }
    Write-Host 'Stop and preserve data: ./scripts/stop_demo.ps1'
} catch {
    # Only controlled lifecycle messages are surfaced, never native exception/config text.
    Write-Error 'Demo startup failed. Check Docker, the local runtime credential file, and the documented mode settings.' -ErrorAction Continue
    exit 1
} finally { Restore-DemoProcessEnvironment -Values $previousEnvironment }
