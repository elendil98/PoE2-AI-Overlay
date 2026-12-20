<#
.SYNOPSIS
    Builds and packages a clean Windows release zip + SHA-256 checksum for GitHub Releases.
.EXAMPLE
    .\release\prepare_release.ps1 -Version "1.2.0"
#>
param(
    [string]$Version = "1.2.0"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    Write-Host "=== [1/4] Running full test suite (pytest) ===" -ForegroundColor Cyan
    .\.venv\Scripts\pytest.exe -v
    if ($LASTEXITCODE -ne 0) {
        throw "Tests failed! Aborting release build."
    }

    Write-Host "`n=== [2/4] Building standalone PoE2-AI-Overlay.exe ===" -ForegroundColor Cyan
    .\build_exe.ps1
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed!"
    }

    Write-Host "`n=== [3/4] Packaging release zip (excluding local config and profiles) ===" -ForegroundColor Cyan
    $DistRoot = Join-Path $PSScriptRoot "dist"
    $StageDir = Join-Path $DistRoot "PoE2-AI-Overlay-v$Version-win64"
    $ZipPath  = Join-Path $DistRoot "PoE2-AI-Overlay-v$Version-win64.zip"
    $HashPath = Join-Path $DistRoot "SHA256SUMS.txt"

    if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
    if (Test-Path $ZipPath)  { Remove-Item $ZipPath -Force }
    New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $StageDir "assets") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $StageDir "data") -Force | Out-Null

    Copy-Item "dist\PoE2-AI-Overlay.exe" (Join-Path $StageDir "PoE2-AI-Overlay.exe")
    if (Test-Path "assets") {
        Copy-Item "assets\*" (Join-Path $StageDir "assets") -Recurse -Force
    }
    foreach ($staticData in @("data\chance_bases.json", "data\poe2_keystones.json", "data\poe2_notables.json")) {
        if (Test-Path $staticData) {
            Copy-Item $staticData (Join-Path $StageDir $staticData)
        }
    }
    if (Test-Path ".env.example") { Copy-Item ".env.example" (Join-Path $StageDir ".env.example") }
    if (Test-Path "README.md")    { Copy-Item "README.md" (Join-Path $StageDir "README.md") }
    if (Test-Path "LICENSE")      { Copy-Item "LICENSE" (Join-Path $StageDir "LICENSE") }

    Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal
    Remove-Item $StageDir -Recurse -Force

    Write-Host "`n=== [4/4] Generating SHA-256 checksum ===" -ForegroundColor Cyan
    $hash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLower()
    $zipName = Split-Path -Leaf $ZipPath
    "$hash  $zipName" | Out-File -FilePath $HashPath -Encoding ascii

    Write-Host "`nRELEASE READY!" -ForegroundColor Green
    Write-Host "  ZIP   : $ZipPath"
    Write-Host "  SHA256: $hash"
    Write-Host "  File  : $HashPath"
}
finally {
    Pop-Location
}
