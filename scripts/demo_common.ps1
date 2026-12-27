# Shared, workspace-scoped Docker Demo lifecycle helpers. No resources are created by dot-sourcing.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-DemoContext {
    $root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant())
        $identity = ([BitConverter]::ToString($algorithm.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant().Substring(0, 12)
    } finally { $algorithm.Dispose() }
    $stateDir = Join-Path $root '.demo'
    return [pscustomobject]@{
        Root = $root
        Identity = $identity
        Project = "ecommerce-agent-demo-$identity"
        StateDir = $stateDir
        EnvFile = (Join-Path $stateDir 'runtime.env')
    }
}

function Invoke-DemoDocker {
    param([Parameter(Mandatory)][string[]]$Arguments)
    $nativePreference = $ErrorActionPreference
    try {
        # Windows PowerShell 5.1 wraps redirected native stderr as ErrorRecord,
        # including successful Docker progress. The native exit code is authoritative.
        $ErrorActionPreference = 'Continue'
        $output = & docker @Arguments 2>$null
        $nativeExitCode = $LASTEXITCODE
    } finally { $ErrorActionPreference = $nativePreference }
    if ($nativeExitCode -ne 0) { throw 'Docker command failed; inspect the local Docker service.' }
    return $output
}

function Get-DemoComposeArguments {
    param($Context, [switch]$OpenAI)
    $arguments = @('compose', '-f', (Join-Path $Context.Root 'compose.yaml'))
    if ($OpenAI) { $arguments += @('-f', (Join-Path $Context.Root 'compose.demo-openai.yaml')) }
    return $arguments + @('-p', $Context.Project, '--env-file', $Context.EnvFile, '--profile', 'demo')
}

function Assert-DemoLabels {
    param($Labels, $Context)
    if ($null -eq $Labels -or $Labels.'com.docker.compose.project' -ne $Context.Project -or
        $Labels.'com.ecommerce-agent.purpose' -ne 'interactive-demo' -or
        $Labels.'com.ecommerce-agent.workspace' -ne $Context.Identity) {
        throw 'Resource ownership does not match this workspace; no cleanup was performed.'
    }
}

function Assert-DemoOwnership {
    param($Context)
    $allowedServices = @('demo-postgres', 'demo-migrate', 'demo-seed-a', 'demo-seed-b', 'app-demo')
    # Compose can reuse exact names even without its project label. Verify those
    # names independently before any migration/start/down can reach their data.
    $expectedResources = @(
        @{ Kind = 'volume'; Name = "$($Context.Project)_demo_postgres_data"; Label = 'com.docker.compose.volume'; Value = 'demo_postgres_data' },
        @{ Kind = 'network'; Name = "$($Context.Project)_demo"; Label = 'com.docker.compose.network'; Value = 'demo' }
    )
    foreach ($expected in $expectedResources) {
        $named = @(Invoke-DemoDocker -Arguments @($expected.Kind, 'ls', '--format', '{{.Name}}', '--filter', "name=$($expected.Name)"))
        if ($expected.Name -in $named) {
            $labels = (Invoke-DemoDocker -Arguments @($expected.Kind, 'inspect', '--format', '{{json .Labels}}', $expected.Name)) | ConvertFrom-Json
            Assert-DemoLabels -Labels $labels -Context $Context
            if ($labels.($expected.Label) -ne $expected.Value) {
                throw 'Named resource ownership does not match; operation refused.'
            }
        }
    }
    $containers = @(Invoke-DemoDocker -Arguments @('ps', '-aq', '--filter', "label=com.docker.compose.project=$($Context.Project)"))
    foreach ($container in $containers) {
        $labels = (Invoke-DemoDocker -Arguments @('inspect', '--format', '{{json .Config.Labels}}', $container)) | ConvertFrom-Json
        Assert-DemoLabels -Labels $labels -Context $Context
        if ($labels.'com.docker.compose.service' -notin $allowedServices) {
            throw 'Unexpected service in the Demo project; no cleanup was performed.'
        }
    }
    $networks = @(Invoke-DemoDocker -Arguments @('network', 'ls', '-q', '--filter', "label=com.docker.compose.project=$($Context.Project)"))
    foreach ($network in $networks) {
        $labels = (Invoke-DemoDocker -Arguments @('network', 'inspect', '--format', '{{json .Labels}}', $network)) | ConvertFrom-Json
        Assert-DemoLabels -Labels $labels -Context $Context
        if ($labels.'com.docker.compose.network' -ne 'demo') {
            throw 'Unexpected network in the Demo project; no cleanup was performed.'
        }
    }
    $volumes = @(Invoke-DemoDocker -Arguments @('volume', 'ls', '-q', '--filter', "label=com.docker.compose.project=$($Context.Project)"))
    foreach ($volume in $volumes) {
        $labels = (Invoke-DemoDocker -Arguments @('volume', 'inspect', '--format', '{{json .Labels}}', $volume)) | ConvertFrom-Json
        Assert-DemoLabels -Labels $labels -Context $Context
        if ($labels.'com.docker.compose.volume' -ne 'demo_postgres_data') {
            throw 'Unexpected volume in the Demo project; no cleanup was performed.'
        }
    }
}

function Set-DemoProcessEnvironment {
    param([hashtable]$Values)
    $previous = @{}
    foreach ($key in $Values.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $Values[$key], 'Process')
    }
    return $previous
}

function Restore-DemoProcessEnvironment {
    param([hashtable]$Values)
    foreach ($key in $Values.Keys) { [Environment]::SetEnvironmentVariable($key, $Values[$key], 'Process') }
}
