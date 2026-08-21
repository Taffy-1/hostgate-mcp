param(
    [switch]$CleanOnly,
    [switch]$OneFile
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PythonExe = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$SpecName = if ($OneFile) { 'packaging\hostgate_control_center_onefile.spec' } else { 'packaging\hostgate_control_center.spec' }
$SpecFile = Join-Path $ProjectRoot $SpecName
$IconFile = Join-Path $ProjectRoot 'packaging\hostgate.ico'
$BuildDir = Join-Path $ProjectRoot 'build'
$DistDir = Join-Path $ProjectRoot 'dist'

if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "Python virtual environment not found: $PythonExe"
}
if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) {
    throw "PyInstaller spec not found: $SpecFile"
}

if (Test-Path -LiteralPath $BuildDir) {
    Remove-Item -LiteralPath $BuildDir -Recurse -Force
}

if ($CleanOnly) {
    if (Test-Path -LiteralPath $DistDir) {
        Remove-Item -LiteralPath $DistDir -Recurse -Force
    }
    Write-Host 'Control Center build artifacts cleaned.'
    exit 0
}

$TargetPath = if ($OneFile) {
    Join-Path $DistDir 'HostGateMCPControlCenter-OneFile.exe'
} else {
    Join-Path $DistDir 'HostGateMCPControlCenter'
}
if (Test-Path -LiteralPath $TargetPath) {
    Remove-Item -LiteralPath $TargetPath -Recurse -Force
}

Push-Location $ProjectRoot
try {
    & $PythonExe -c "from control_center.icons import write_windows_icon; write_windows_icon(r'$IconFile')"
    if ($LASTEXITCODE -ne 0) {
        throw "Control Center icon generation failed with exit code $LASTEXITCODE."
    }

    & $PythonExe -m PyInstaller --noconfirm --clean $SpecFile
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}

$Exe = if ($OneFile) {
    Join-Path $DistDir 'HostGateMCPControlCenter-OneFile.exe'
} else {
    Join-Path $DistDir 'HostGateMCPControlCenter\HostGateMCPControlCenter.exe'
}
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) {
    throw "Expected Control Center executable was not produced: $Exe"
}

Write-Host "Built: $Exe"
