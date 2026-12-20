$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot '.venv\Scripts\python.exe'
$pyinstaller = Join-Path $repoRoot '.venv\Scripts\pyinstaller.exe'
if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $pyinstaller)) {
    throw 'Run scripts\setup.ps1 first. It installs the pinned build tools.'
}

Push-Location $repoRoot
try {
    $product = (& $python -c 'import json; from sentinel.product import PRODUCT; print(json.dumps(PRODUCT.packaging_metadata()))') | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw 'Product metadata could not be read.' }

    # The versions that decide what's inside, besides this commit.
    & $python -VV
    & $python -m pip list --format=freeze | Select-String -Pattern '^(pyinstaller|pyside6|shiboken6)'

    & $python .\scripts\render_version_info.py
    if ($LASTEXITCODE -ne 0) { throw 'Version metadata rendering failed.' }

    & $python .\scripts\render_icon.py
    if ($LASTEXITCODE -ne 0) { throw 'Icon rendering failed.' }

    & $pyinstaller --noconfirm --clean .\packaging\UsageLoop.spec
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

    $isccCandidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 7\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles} 'Inno Setup 7\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe')
    )
    $iscc = $isccCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    if (-not $iscc) {
        throw 'Inno Setup compiler not found. Install the current per-user Inno Setup compiler first.'
    }
    $runtimes = @(Get-ChildItem -LiteralPath ".\dist\$($product.dist_folder_name)\_internal" -File |
        Where-Object Name -Match '^python3\d+\.dll$')
    if ($runtimes.Count -ne 1) { throw "Expected one Python runtime in the build, found $($runtimes.Count)." }
    $installerBaseName = [IO.Path]::GetFileNameWithoutExtension($product.installer_filename)
    & $iscc "/DAppName=$($product.display_name)" "/DAppIconFile=$($product.icon_filename)" "/DDistFolder=$($product.dist_folder_name)" "/DLegacyInstallFolder=$($product.legacy_install_folder)" "/DAppVersion=$($product.version)" "/DAppExeName=$($product.executable_name)" "/DAppPublisher=$($product.publisher)" "/DAppId=$($product.app_id)" "/DAppIdGuid=$($product.app_id_guid)" "/DInstallerBaseName=$installerBaseName" "/DPythonRuntime=$($runtimes[0].Name)" .\packaging\UsageLoop.iss
    if ($LASTEXITCODE -ne 0) { throw 'Installer build failed.' }

    $installerPath = Join-Path $repoRoot "dist\$($product.installer_filename)"
    $checksumPath = Join-Path $repoRoot "dist\$($product.checksum_filename)"
    $checksum = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath $checksumPath -Value "$checksum  $($product.installer_filename)" -Encoding ascii
}
finally {
    Pop-Location
}

Write-Output "Runnable: $repoRoot\dist\$($product.dist_folder_name)\$($product.executable_name)"
Write-Output "Installer: $installerPath"
Write-Output "Checksum: $checksumPath"
