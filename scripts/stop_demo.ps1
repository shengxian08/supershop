[CmdletBinding()]
param([switch]$DeleteData)

. (Join-Path $PSScriptRoot 'demo_common.ps1')
$previousEnvironment = @{}
try {
    $context = Get-DemoContext
    if (-not (Test-Path -LiteralPath $context.EnvFile)) {
        Write-Host 'No local Demo runtime state; nothing was stopped or deleted.'
        exit 0
    }
    $credential = Get-Content -LiteralPath $context.EnvFile -Raw
    if ($credential.Trim() -notmatch '^POSTGRES_PASSWORD=([a-f0-9]{64})$') {
        throw 'Invalid runtime credential file.'
    }
    $previousEnvironment = Set-DemoProcessEnvironment -Values @{
        POSTGRES_PASSWORD = $Matches[1]
        ECOMMERCE_DEMO_WORKSPACE_ID = $context.Identity
        ECOMMERCE_AGENT_ENVIRONMENT = 'demo'
        APP_ENV = 'demo'
    }
    Assert-DemoOwnership -Context $context
    $compose = Get-DemoComposeArguments -Context $context
    # Ownership was checked for every container/network/volume with this exact project label.
    # Never use --remove-orphans, --volumes or any global prune command.
    Invoke-DemoDocker -Arguments ($compose + @('down', '--timeout', '20')) | Out-Null
    if ($DeleteData) {
        $volumeName = "$($context.Project)_demo_postgres_data"
        $ownedVolumes = @(Invoke-DemoDocker -Arguments @('volume', 'ls', '-q', '--filter',
            "label=com.docker.compose.project=$($context.Project)"))
        if ($volumeName -in $ownedVolumes) {
            Invoke-DemoDocker -Arguments @('volume', 'rm', $volumeName) | Out-Null
        }
        Write-Host 'Stopped this workspace Demo and removed its verified Demo data volume.'
    } else { Write-Host 'Stopped this workspace Demo. Its database volume and sessions were preserved.' }
} catch {
    Write-Error 'Demo stop failed or resource ownership did not match. No global cleanup was attempted.' -ErrorAction Continue
    exit 1
} finally { Restore-DemoProcessEnvironment -Values $previousEnvironment }
