[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Snapshot,
    [ValidateSet('A', 'B', 'C')][string]$Strategy = 'A',
    [ValidateSet('deterministic', 'openai')][string]$Provider = 'deterministic',
    [ValidateSet('singapore', 'beijing')][string]$Region = 'singapore',
    [string]$Model = 'qwen3.8-flash',
    [ValidateRange(8010, 8999)][int]$Port = 8016,
    [ValidateRange(10, 180)][int]$ModelTimeoutSeconds = 45,
    [ValidateRange(60, 360)][int]$RunTimeoutSeconds = 120,
    [ValidateRange(256, 8192)][int]$MaxOutputTokens = 4096,
    [string]$Python = 'python',
    [switch]$CompactShoppingPayload,
    [switch]$ReuseImage
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($ModelTimeoutSeconds -ge $RunTimeoutSeconds) {
    throw 'Model timeout must be shorter than the overall run timeout.'
}
if ($CompactShoppingPayload -and $Provider -ne 'openai') {
    throw 'Shopping payload compaction requires the DashScope evaluation provider.'
}
$snapshotPath = (Resolve-Path -LiteralPath $Snapshot).Path
$snapshotSource = Join-Path $snapshotPath 'source'
$verifyScript = Join-Path $PSScriptRoot 'customer_source_snapshot.py'
$versionJson = & $Python -B $verifyScript --verify $snapshotPath
if ($LASTEXITCODE -ne 0) { throw 'Source snapshot verification failed.' }
$digest = ($versionJson | ConvertFrom-Json).source_sha256
if ($digest -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid source digest.' }

$shortDigest = $digest.Substring(0, 16)
$project = "supershop-quality-$Port-$shortDigest"
$image = "enterprise-ecommerce-agent:quality-$shortDigest"
$compose = Join-Path $snapshotSource 'compose.portfolio-demo.yaml'
$composeArgs = @('compose', '--project-name', $project, '--file', $compose)
$qualityVariables = @{
    PORTFOLIO_QUALITY_PROFILE = 'true'
    PORTFOLIO_QUALITY_STRATEGY = $Strategy
    PORTFOLIO_QUALITY_COMPACT_SHOPPING_PAYLOAD = ([bool]$CompactShoppingPayload).ToString().ToLowerInvariant()
    PORTFOLIO_QUALITY_SOURCE_SHA256 = $digest
    PORTFOLIO_QUALITY_OPENAI_REGION = $Region
    PORTFOLIO_QUALITY_OPENAI_MODEL = $Model
    PORTFOLIO_QUALITY_OPENAI_API_KEY = ''
    PORTFOLIO_DEEPSEEK_API_KEY = ''
    PORTFOLIO_DEMO_WORKSPACE_ID = $shortDigest
    PORTFOLIO_DEMO_IMAGE = $image
    PORTFOLIO_DEMO_PORT = "$Port"
    PORTFOLIO_MODEL_PROVIDER = $Provider
    PORTFOLIO_SHOPPING_DIALOGUE_V2_ENABLED = 'true'
    PORTFOLIO_CONVERSATION_ENABLED = 'true'
    PORTFOLIO_POSTGRES_PASSWORD = [Guid]::NewGuid().ToString('N')
    PORTFOLIO_DEMO_SESSION_KEY = [Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
    PORTFOLIO_QUALITY_MAX_RESERVED_TOKENS = '1000000'
    PORTFOLIO_AGENT_MAX_STEPS = '12'
    PORTFOLIO_AGENT_MAX_TOOL_CALLS = '8'
    PORTFOLIO_AGENT_RUN_TIMEOUT_SECONDS = "$RunTimeoutSeconds"
    PORTFOLIO_AGENT_MODEL_TIMEOUT_SECONDS = "$ModelTimeoutSeconds"
    PORTFOLIO_AGENT_MAX_OUTPUT_TOKENS = "$MaxOutputTokens"
}
if ($Provider -eq 'openai') {
    $qualityVariables.PORTFOLIO_QUALITY_OPENAI_API_KEY = $env:DASHSCOPE_API_KEY
    if (-not $qualityVariables.PORTFOLIO_QUALITY_OPENAI_API_KEY) {
        throw 'DASHSCOPE_API_KEY is required for the Qwen provider.'
    }
}
$previous = @{}
try {
    foreach ($name in $qualityVariables.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, $qualityVariables[$name])
    }
    $projectLabel = "label=com.docker.compose.project=$project"
    $existing = @(& docker ps -aq --filter $projectLabel)
    if ($LASTEXITCODE -ne 0) { throw 'Docker container inventory failed.' }
    $existing += @(& docker volume ls -q --filter $projectLabel)
    if ($LASTEXITCODE -ne 0) { throw 'Docker volume inventory failed.' }
    if ($existing) { throw "Project $project already exists. Use a fresh port and database." }
    if (-not $ReuseImage) {
        & docker build --target portfolio-demo --label "com.ecommerce-agent.quality-source=$digest" `
            --tag $image $snapshotSource
        if ($LASTEXITCODE -ne 0) { throw 'Quality Demo image build failed.' }
    }
    $imageDigest = & docker image inspect --format '{{ index .Config.Labels "com.ecommerce-agent.quality-source" }}' $image
    if ($LASTEXITCODE -ne 0 -or $imageDigest -cne $digest) { throw 'Image source label mismatch.' }
    & docker @composeArgs up -d --no-build --wait --wait-timeout 180
    if ($LASTEXITCODE -ne 0) { throw "Quality Demo startup failed in project $project." }
    $meta = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/demo/meta" -TimeoutSec 10
    if ($meta.quality_source_sha256 -cne $digest -or $meta.quality_strategy -cne $Strategy `
        -or $meta.quality_profile -ne $true -or $meta.checkout_payment_mode -cne 'disabled' `
        -or $meta.quality_limits.model_timeout_seconds -ne $ModelTimeoutSeconds `
        -or $meta.quality_limits.run_timeout_seconds -ne $RunTimeoutSeconds `
        -or $meta.quality_limits.max_output_tokens -ne $MaxOutputTokens) {
        throw 'Running Demo profile identity does not match the requested configuration.'
    }
    if ($meta.quality_compact_shopping_payload -ne [bool]$CompactShoppingPayload) {
        throw 'Running Demo compaction setting does not match the requested configuration.'
    }
    Write-Output "Quality Demo ready at http://127.0.0.1:$Port/demo ($project, strategy $Strategy)"
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name])
    }
}
