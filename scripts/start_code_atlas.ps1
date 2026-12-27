[CmdletBinding()]
param([ValidateRange(1024, 65535)][int]$Port = 5174)

$ErrorActionPreference = 'Stop'
$atlasFrontend = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\frontend'))
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    throw 'Node.js 24 is required to start Code Atlas.'
}
if (-not (Test-Path -LiteralPath (Join-Path $atlasFrontend 'node_modules\vite\bin\vite.js'))) {
    throw 'Frontend dependencies are missing. Run npm ci in the frontend directory first.'
}
Write-Host "Code Atlas: http://127.0.0.1:$Port/learn"
Write-Host 'No database, Docker or model key is required. Press Ctrl+C to stop.'
Push-Location -LiteralPath $atlasFrontend
try {
    & npm.cmd run dev -- --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Code Atlas could not start. Check whether the selected port is already in use.' }
} finally {
    Pop-Location
}
