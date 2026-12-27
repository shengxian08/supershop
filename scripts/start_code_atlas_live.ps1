[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)][int]$Port = 8002,
    [ValidateRange(1024, 65535)][int]$PostgresPort = 15434
)

$ErrorActionPreference = 'Stop'
$atlasRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$atlasPython = Join-Path $atlasRoot '.venv-account\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $atlasPython)) {
    throw 'The project Python environment .venv-account is required.'
}
Push-Location -LiteralPath $atlasRoot
try {
    & $atlasPython (Join-Path $PSScriptRoot 'code_atlas_live.py') --port $Port --postgres-port $PostgresPort
    if ($LASTEXITCODE -ne 0) { throw 'Code Atlas live startup failed. See the diagnostic above.' }
} finally { Pop-Location }
