$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$bridge = Join-Path $repoRoot "image_autosave_bridge.py"

if (-not (Test-Path $python)) {
    throw "Python virtual environment not found: $python"
}

& $python $bridge @args
exit $LASTEXITCODE
