# Builds a portable review copy that runs beside an installed UsageLoop.
# See packaging/preview.py for what it keeps separate and what it won't do.
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot '.venv\Scripts\python.exe'
$pyinstaller = Join-Path $repoRoot '.venv\Scripts\pyinstaller.exe'

Push-Location $repoRoot
try {
    foreach ($script in 'render_version_info.py', 'render_icon.py') {
        & $python ".\scripts\$script"
        if ($LASTEXITCODE -ne 0) { throw "$script failed." }
    }
    & $pyinstaller --noconfirm --clean .\packaging\UsageLoop.spec -- --preview
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
    $version = & $python -c 'from sentinel.product import PRODUCT; print(PRODUCT.version)'
    $archive = Join-Path $repoRoot "dist\UsageLoop-Preview-$version.zip"
    Compress-Archive -Path '.\dist\UsageLoop Preview' -DestinationPath $archive -Force
}
finally {
    Pop-Location
}

Write-Output "Runnable: $repoRoot\dist\UsageLoop Preview\UsageLoop Preview.exe"
Write-Output "Archive: $archive"
