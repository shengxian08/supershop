[CmdletBinding()]
param([switch]$PreserveData)

. (Join-Path $PSScriptRoot 'portfolio_demo_common.ps1')
$previous = @{}
try {
    $context = Get-PortfolioDemoContext
    if (-not (Test-Path -LiteralPath $context.EnvFile)) { Write-Host 'No Portfolio Demo resources are registered.'; exit 0 }
    $previous = Set-PortfolioEnvironment $context
    Assert-PortfolioOwnership $context
    $compose = Get-PortfolioComposeArguments $context
    Invoke-PortfolioDocker ($compose + @('down', '--timeout', '20')) | Out-Null
    if (-not $PreserveData) {
        $volumes = @(Invoke-PortfolioDocker @('volume', 'ls', '-q', '--filter', "label=com.docker.compose.project=$($context.Project)"))
        foreach ($volume in $volumes) {
            $labels = (Invoke-PortfolioDocker @('volume', 'inspect', '--format', '{{json .Labels}}', $volume)) | ConvertFrom-Json
            Assert-PortfolioLabels $labels $context
            Invoke-PortfolioDocker @('volume', 'rm', $volume) | Out-Null
        }
        $resolvedState = [IO.Path]::GetFullPath($context.StateDir)
        $resolvedRoot = [IO.Path]::GetFullPath($context.Root) + [IO.Path]::DirectorySeparatorChar
        if (-not $resolvedState.StartsWith($resolvedRoot, [StringComparison]::OrdinalIgnoreCase)) { throw 'State path is outside workspace.' }
        Remove-Item -LiteralPath $context.EnvFile -Force
        if (-not (Get-ChildItem -LiteralPath $context.StateDir -Force)) { Remove-Item -LiteralPath $context.StateDir -Force }
        Write-Host 'Stopped and removed only this workspace Portfolio Demo containers, network, volume and runtime key.'
    } else { Write-Host 'Stopped this Portfolio Demo and preserved its verified database volume for restart testing.' }
} catch {
    Write-Error 'Portfolio Demo cleanup stopped because resource ownership could not be verified.' -ErrorAction Continue
    exit 1
} finally { Restore-PortfolioEnvironment $previous }
