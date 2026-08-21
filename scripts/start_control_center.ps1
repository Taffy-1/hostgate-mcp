[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = (Resolve-Path (Join-Path $ScriptDirectory "..")).Path
$Pythonw = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (Test-Path -LiteralPath $Pythonw -PathType Leaf) {
    $Executable = $Pythonw
}
elseif (Test-Path -LiteralPath $Python -PathType Leaf) {
    $Executable = $Python
}
else {
    throw "Python virtual environment not found under $ProjectRoot\.venv"
}

Start-Process `
    -FilePath $Executable `
    -ArgumentList @("-m", "control_center.app") `
    -WorkingDirectory $ProjectRoot
