# Optional standalone Windows .exe builder using PyInstaller
# Usage: .\build_exe.ps1

$ErrorActionPreference = "Stop"

Write-Host "Ensuring PyInstaller is installed in .venv..."
.\.venv\Scripts\python.exe -m pip install --upgrade pyinstaller

Write-Host "Building PoE2-AI-Advisor.exe..."
.\.venv\Scripts\pyinstaller.exe `
    --noconfirm `
    --windowed `
    --onefile `
    --name "PoE2-AI-Advisor" `
    --icon "assets\app_icon.png" `
    --add-data "assets;assets" `
    src\poe2_overlay\main.py

Write-Host "Build complete! Output: dist\PoE2-AI-Advisor.exe"
