Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-PortfolioDemoContext {
    $root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $identity = ([BitConverter]::ToString($algorithm.ComputeHash(
            [Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant())
        ))).Replace('-', '').ToLowerInvariant().Substring(0, 12)
    } finally { $algorithm.Dispose() }
    $state = Join-Path $root '.portfolio-demo'
    [pscustomobject]@{
        Root = $root
        Identity = $identity
        Project = "ecommerce-agent-portfolio-$identity"
        StateDir = $state
        EnvFile = (Join-Path $state 'runtime.env')
        ComposeFile = (Join-Path $root 'compose.portfolio-demo.yaml')
    }
}

function Invoke-PortfolioDocker {
    param([Parameter(Mandatory)][string[]]$Arguments)
    $old = $ErrorActionPreference
    try { $ErrorActionPreference = 'Continue'; $output = & docker @Arguments 2>$null; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $old }
    if ($code -ne 0) { throw 'Docker command failed.' }
    return $output
}

function Get-PortfolioComposeArguments {
    param($Context)
    @('compose', '-f', $Context.ComposeFile, '-p', $Context.Project, '--env-file', $Context.EnvFile)
}

function Assert-PortfolioLabels {
    param($Labels, $Context)
    if ($null -eq $Labels -or $Labels.'com.docker.compose.project' -ne $Context.Project -or
        $Labels.'com.ecommerce-agent.purpose' -ne 'portfolio-demo' -or
        $Labels.'com.ecommerce-agent.workspace' -ne $Context.Identity) {
        throw 'Portfolio Demo resource ownership mismatch.'
    }
}

function Assert-PortfolioOwnership {
    param($Context)
    $allowed = @('portfolio-postgres', 'portfolio-migrate', 'portfolio-seed', 'portfolio-app')
    $containers = @(Invoke-PortfolioDocker @('ps', '-aq', '--filter', "label=com.docker.compose.project=$($Context.Project)"))
    foreach ($id in $containers) {
        $labels = (Invoke-PortfolioDocker @('inspect', '--format', '{{json .Config.Labels}}', $id)) | ConvertFrom-Json
        Assert-PortfolioLabels $labels $Context
        if ($labels.'com.docker.compose.service' -notin $allowed) { throw 'Unexpected Portfolio Demo service.' }
    }
    foreach ($kind in @('network', 'volume')) {
        $ids = @(Invoke-PortfolioDocker @($kind, 'ls', '-q', '--filter', "label=com.docker.compose.project=$($Context.Project)"))
        foreach ($id in $ids) {
            $labels = (Invoke-PortfolioDocker @($kind, 'inspect', '--format', '{{json .Labels}}', $id)) | ConvertFrom-Json
            Assert-PortfolioLabels $labels $Context
        }
    }
}

function Set-PortfolioEnvironment {
    param($Context)
    $values = @{}
    foreach ($line in Get-Content -LiteralPath $Context.EnvFile) {
        $key, $value = $line.Split('=', 2)
        $values[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $value, 'Process')
    }
    return $values
}

function Restore-PortfolioEnvironment {
    param([hashtable]$Values)
    foreach ($key in $Values.Keys) { [Environment]::SetEnvironmentVariable($key, $Values[$key], 'Process') }
}
