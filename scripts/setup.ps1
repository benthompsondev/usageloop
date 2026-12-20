$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPath = Join-Path $repoRoot '.venv'

$pythonCommand = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($version in @('3.14', '3.13', '3.12', '3.11')) {
        & py "-$version" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' *> $null
        if ($LASTEXITCODE -eq 0) {
            $pythonCommand = @('py', "-$version")
            break
        }
    }
}

if (-not $pythonCommand -and (Get-Command python -ErrorAction SilentlyContinue)) {
    & python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
    if ($LASTEXITCODE -eq 0) {
        $pythonCommand = @('python')
    }
}

if (-not $pythonCommand) {
    throw 'Python 3.11 or newer is required. No compatible local interpreter was found.'
}

if (-not (Test-Path -LiteralPath $venvPath)) {
    if ($pythonCommand.Count -eq 2) {
        & $pythonCommand[0] $pythonCommand[1] -m venv $venvPath
    }
    else {
        & $pythonCommand[0] -m venv $venvPath
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to create the local virtual environment.'
    }
}

$venvPython = Join-Path $venvPath 'Scripts\python.exe'
& $venvPython -m pip install --require-hashes --requirement (Join-Path $repoRoot 'packaging\requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Failed to install the pinned build and test packages.' }
& $venvPython -m pip install --editable $repoRoot --no-deps --no-build-isolation
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to install UsageLoop in the local virtual environment.'
}

Write-Output 'UsageLoop is ready.'
Write-Output 'Desktop: .\.venv\Scripts\usageloop.exe'
Write-Output 'Run: .\sentinel.ps1 doctor'
Write-Output 'Then: .\sentinel.ps1 sample'
Write-Output 'Inspect Phase 2 safely: .\sentinel.ps1 chain --dry-run'
