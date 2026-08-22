[CmdletBinding()]
param(
    [string]$TaskName = "Local File MCP HTTP Server",
    [ValidateRange(0, 300)]
    [int]$StartupDelaySeconds = 15,
    [switch]$NoStart,
    [switch]$Elevated
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$StartScript = Join-Path $ProjectRoot "scripts\start_mcp.ps1"
$InstallerScript = $MyInvocation.MyCommand.Path
$LogDirectory = Join-Path $ProjectRoot "logs"
$PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null

function Test-IsAdministrator {
    $Identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = [System.Security.Principal.WindowsPrincipal]::new($Identity)
    return $Principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Start-ElevatedInstaller {
    $Quote = [char]34
    $Arguments = "-NoLogo -NoProfile -ExecutionPolicy Bypass -File $Quote$InstallerScript$Quote -TaskName $Quote$TaskName$Quote -StartupDelaySeconds $StartupDelaySeconds -Elevated"

    if ($NoStart) {
        $Arguments = "$Arguments -NoStart"
    }

    try {
        $Process = Start-Process -FilePath $PowerShellExe -Verb RunAs -ArgumentList $Arguments -Wait -PassThru
    }
    catch {
        throw "Administrator elevation was cancelled or failed: $($_.Exception.Message)"
    }

    if ($Process.ExitCode -ne 0) {
        throw "Elevated scheduled-task installer exited with code $($Process.ExitCode)."
    }
}

if (-not (Test-Path -LiteralPath $StartScript -PathType Leaf)) {
    throw "Unified startup script not found: $StartScript"
}

if (-not (Test-Path -LiteralPath $PowerShellExe -PathType Leaf)) {
    throw "Windows PowerShell executable not found: $PowerShellExe"
}

if (-not (Test-IsAdministrator)) {
    if ($Elevated) {
        throw "The installer requested elevation but the elevated process is still not running as administrator."
    }

    Write-Host ""
    Write-Host "Administrator permission is required once to install or replace the scheduled task." -ForegroundColor Yellow
    Write-Host "A Windows UAC prompt will open now."
    Write-Host ""

    Start-ElevatedInstaller

    Write-Host ""
    Write-Host "Scheduled-task installation completed in the elevated process." -ForegroundColor Green
    Write-Host ""
    exit 0
}

$ParseErrors = $null
$ParseTokens = $null
[System.Management.Automation.Language.Parser]::ParseFile($StartScript, [ref]$ParseTokens, [ref]$ParseErrors) | Out-Null

if ($null -ne $ParseErrors -and $ParseErrors.Count -gt 0) {
    $Messages = ($ParseErrors | ForEach-Object { $_.Message }) -join "; "
    throw "start_mcp.ps1 contains PowerShell syntax errors: $Messages"
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$Quote = [char]34
$TaskArguments = "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Quote$StartScript$Quote"
$Action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument $TaskArguments -WorkingDirectory $ProjectRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser

if ($StartupDelaySeconds -gt 0) {
    $Trigger.Delay = "PT$($StartupDelaySeconds)S"
}

$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
$Task = New-ScheduledTask -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings

$ExistingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($null -ne $ExistingTask) {
    Write-Host ""
    Write-Host "Existing scheduled task found and will be replaced:" -ForegroundColor Yellow
    Write-Host "  $TaskName"
}

try {
    Register-ScheduledTask -TaskName $TaskName -InputObject $Task -Force | Out-Null
}
catch {
    throw "Failed to register scheduled task '$TaskName': $($_.Exception.Message)"
}

$InstalledTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop

Write-Host ""
Write-Host "Scheduled task installed:" -ForegroundColor Green
Write-Host "  $TaskName"
Write-Host ""
Write-Host "User:"
Write-Host "  $CurrentUser"
Write-Host ""
Write-Host "Run level:"
Write-Host "  $($InstalledTask.Principal.RunLevel)"
Write-Host ""
Write-Host "Trigger:"
Write-Host "  At logon, delay $StartupDelaySeconds seconds"
Write-Host ""
Write-Host "Unified entry:"
Write-Host "  $StartScript"
Write-Host ""
Write-Host "Supervisor log:"
Write-Host "  $(Join-Path $LogDirectory 'startup.log')"

if (-not $NoStart) {
    Write-Host ""
    Write-Host "Starting scheduled task now..."

    try {
        Start-ScheduledTask -TaskName $TaskName
        Start-Sleep -Seconds 3
        $TaskState = (Get-ScheduledTask -TaskName $TaskName).State
        $Info = Get-ScheduledTaskInfo -TaskName $TaskName

        Write-Host "Task launch requested." -ForegroundColor Green
        Write-Host "State: $TaskState"
        Write-Host "LastTaskResult: $($Info.LastTaskResult)"
    }
    catch {
        Write-Warning "Task was installed but could not be started immediately: $($_.Exception.Message)"
    }
}

Write-Host ""
Write-Host "Useful checks:"
Write-Host "  powershell -NoProfile -Command " -NoNewline
Write-Host ([char]34) -NoNewline
Write-Host "Get-ScheduledTask -TaskName '$TaskName' | Format-List TaskName,State" -NoNewline
Write-Host ([char]34)
Write-Host ""
