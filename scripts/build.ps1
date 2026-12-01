$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    uv sync --extra dev --extra build
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to sync build dependencies."
    }

    uv run --extra build pyinstaller `
        --clean `
        --noconfirm `
        --onefile `
        --console `
        --name serverscope `
        --paths src `
        --add-data "config\actions.toml;config" `
        src\serverscope\main.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed to build ServerScope."
    }
}
finally {
    Pop-Location
}
