# Optional standalone Windows .exe builder using PyInstaller
# Usage: .\build_exe.ps1

$ErrorActionPreference = "Stop"

Write-Host "Ensuring PyInstaller & Pillow are installed in .venv..."
.\.venv\Scripts\python.exe -m pip install --upgrade pyinstaller pillow

Write-Host "Building PoE2-AI-Overlay.exe..."
.\.venv\Scripts\pyinstaller.exe `
    --noconfirm `
    --windowed `
    --onefile `
    --name "PoE2-AI-Overlay" `
    --icon "assets\app_icon.png" `
    --add-data "assets;assets" `
    --add-data "data\chance_bases.json;data" `
    --add-data "data\poe2_keystones.json;data" `
    --add-data "data\poe2_notables.json;data" `
    src\poe2_overlay\main.py

Write-Host "Build complete! Output: dist\PoE2-AI-Overlay.exe"
