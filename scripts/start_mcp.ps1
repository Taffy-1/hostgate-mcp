[CmdletBinding()]
param(
    [string]$TunnelName = "local-file-mcp",
    [ValidateSet("auto", "http2", "quic")]
    [string]$TunnelProtocol = "http2",
    [string]$CloudflaredPath = "C:\Cloudflared\bin\cloudflared.exe",
    [string]$TunnelConfigPath = "C:\Windows\System32\config\systemprofile\.cloudflared\config.yml",
    [int]$ServerPort = 8000,
    [int]$ServerStartupTimeoutSeconds = 20,
    [int]$TunnelStartupTimeoutSeconds = 30,
    [int]$HealthCheckIntervalSeconds = 20,
    [int]$PublicFailureThreshold = 3,
    [int]$StatusLogIntervalMinutes = 15,
    [switch]$Once,
    [switch]$ShowWindows
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = (Resolve-Path (Join-Path $ScriptDirectory "..")).Path
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$ServerScript = Join-Path $ProjectRoot "server_http.py"
$SecretConfig = Join-Path $ProjectRoot "config\secrets.toml"
$OAuthConfig = Join-Path $ProjectRoot "config\oauth.toml"
$PermissionConfig = Join-Path $ProjectRoot "config\permissions.toml"
$LogDirectory = Join-Path $ProjectRoot "logs"
$SupervisorLog = Join-Path $LogDirectory "startup.log"
$ServerStdoutLog = Join-Path $LogDirectory "server_http.stdout.log"
$ServerStderrLog = Join-Path $LogDirectory "server_http.stderr.log"
$TunnelStdoutLog = Join-Path $LogDirectory "cloudflared.stdout.log"
$TunnelStderrLog = Join-Path $LogDirectory "cloudflared.stderr.log"
$LocalMetadataUrl = "http://127.0.0.1:$ServerPort/.well-known/oauth-authorization-server"

New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null

$script:PublicBaseUrl = $null
$script:PublicMetadataUrl = $null
$script:ServerProcess = $null
$script:TunnelProcess = $null
$script:LastStatusLog = Get-Date
$script:SupervisorMutex = $null
$script:OwnsSupervisorMutex = $false

function Write-Log {
    param(
        [Parameter(Mandatory)]
        [ValidateSet("INFO", "OK", "WARN", "ERROR")]
        [string]$Level,
        [Parameter(Mandatory)]
        [string]$Message
    )

    $Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $Line = "[$Timestamp] [$Level] $Message"

    try {
        Add-Content -LiteralPath $SupervisorLog -Value $Line -Encoding UTF8
    }
    catch {
    }

    $Color = "Cyan"

    if ($Level -eq "OK") {
        $Color = "Green"
    }
    elseif ($Level -eq "WARN") {
        $Color = "Yellow"
    }
    elseif ($Level -eq "ERROR") {
        $Color = "Red"
    }

    Write-Host $Line -ForegroundColor $Color
}

function Assert-FileExists {
    param(
        [Parameter(Mandatory)]
        [string]$Path,
        [Parameter(Mandatory)]
        [string]$Description
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Description not found: $Path"
    }
}

function Rotate-LogFile {
    param(
        [Parameter(Mandatory)]
        [string]$Path,
        [int]$MaxSizeMB = 10
    )

    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
            return
        }

        $Item = Get-Item -LiteralPath $Path

        if ($Item.Length -lt ($MaxSizeMB * 1MB)) {
            return
        }

        $Backup = "$Path.1"

        if (Test-Path -LiteralPath $Backup -PathType Leaf) {
            Remove-Item -LiteralPath $Backup -Force
        }

        Move-Item -LiteralPath $Path -Destination $Backup -Force
    }
    catch {
        Write-Log -Level "WARN" -Message "Unable to rotate log file: $Path"
    }
}

function Enter-SupervisorLock {
    $CreatedNew = $false
    $script:SupervisorMutex = [System.Threading.Mutex]::new($true, "Local\LocalFileMCP.V1.Supervisor", [ref]$CreatedNew)

    if (-not $CreatedNew) {
        Write-Log -Level "INFO" -Message "Another Local File MCP supervisor is already running. Exiting."
        return $false
    }

    $script:OwnsSupervisorMutex = $true
    return $true
}

function Exit-SupervisorLock {
    if ($null -eq $script:SupervisorMutex) {
        return
    }

    if ($script:OwnsSupervisorMutex) {
        try {
            $script:SupervisorMutex.ReleaseMutex()
        }
        catch {
        }
    }

    try {
        $script:SupervisorMutex.Dispose()
    }
    catch {
    }

    $script:SupervisorMutex = $null
    $script:OwnsSupervisorMutex = $false
}

function Wait-Until {
    param(
        [Parameter(Mandatory)]
        [scriptblock]$Condition,
        [Parameter(Mandatory)]
        [int]$TimeoutSeconds,
        [int]$IntervalMilliseconds = 500
    )

    $Deadline = (Get-Date).AddSeconds($TimeoutSeconds)

    while ((Get-Date) -lt $Deadline) {
        try {
            if (& $Condition) {
                return $true
            }
        }
        catch {
        }

        Start-Sleep -Milliseconds $IntervalMilliseconds
    }

    return $false
}

function Test-LocalMcp {
    try {
        $Metadata = Invoke-RestMethod -Uri $LocalMetadataUrl -Method Get -TimeoutSec 2 -ErrorAction Stop
        return ($null -ne $Metadata.issuer)
    }
    catch {
        return $false
    }
}

function Test-PublicMcp {
    if (-not $script:PublicMetadataUrl) {
        return $false
    }

    try {
        $Metadata = Invoke-RestMethod -Uri $script:PublicMetadataUrl -Method Get -TimeoutSec 5 -ErrorAction Stop

        if ($null -eq $Metadata.issuer) {
            return $false
        }

        $ActualIssuer = ([string]$Metadata.issuer).TrimEnd("/")
        return ($ActualIssuer -eq $script:PublicBaseUrl)
    }
    catch {
        return $false
    }
}

function Get-PortListener {
    param(
        [Parameter(Mandatory)]
        [int]$Port
    )

    try {
        return (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1)
    }
    catch {
        return $null
    }
}

function Test-ProcessAlive {
    param(
        $Process
    )

    if ($null -eq $Process) {
        return $false
    }

    try {
        return (-not $Process.HasExited)
    }
    catch {
        return $false
    }
}

function Get-CloudflaredService {
    try {
        return (Get-Service -Name "Cloudflared" -ErrorAction SilentlyContinue)
    }
    catch {
        return $null
    }
}

function Initialize-Configuration {
    Write-Log -Level "INFO" -Message "Validating Local File MCP project."

    Assert-FileExists -Path $PythonExe -Description "Python virtual environment"
    Assert-FileExists -Path $ServerScript -Description "HTTP MCP server"
    Assert-FileExists -Path $SecretConfig -Description "Secret configuration"
    Assert-FileExists -Path $OAuthConfig -Description "OAuth configuration"
    Assert-FileExists -Path $PermissionConfig -Description "Permission configuration"
    Assert-FileExists -Path $CloudflaredPath -Description "cloudflared executable"

    Write-Log -Level "OK" -Message "cloudflared: $CloudflaredPath"

    $Service = Get-CloudflaredService

    if ($null -ne $Service) {
        Write-Log -Level "OK" -Message "Cloudflared Windows service detected. State: $($Service.Status)"
    }
    else {
        Write-Log -Level "WARN" -Message "Cloudflared Windows service was not found."
    }

    if (Test-Path -LiteralPath $TunnelConfigPath -PathType Leaf) {
        Write-Log -Level "OK" -Message "Cloudflare Tunnel config: $TunnelConfigPath"
    }
    else {
        if ($null -ne $Service -and $Service.Status -eq "Running") {
            Write-Log -Level "WARN" -Message "Tunnel config is not readable from this user session, but the Cloudflared Windows service is already running."
        }
        else {
            throw "Cloudflare Tunnel config not found or not readable: $TunnelConfigPath"
        }
    }

    Push-Location $ProjectRoot

    try {
        $PublicBaseOutput = & $PythonExe -c "from core.oauth_config import load_oauth_config; print(load_oauth_config().public_base_url)"

        if ($LASTEXITCODE -ne 0) {
            throw "Failed to load OAuth configuration."
        }

        $script:PublicBaseUrl = ([string]($PublicBaseOutput | Select-Object -Last 1)).Trim().TrimEnd("/")

        if (-not $script:PublicBaseUrl.StartsWith("https://")) {
            throw "public_base_url must use HTTPS."
        }

        & $PythonExe -c "from core.secrets import get_owner_password_hash; from auth.passwords import validate_owner_password_hash; validate_owner_password_hash(get_owner_password_hash()); print('SECRET_OK')" | Out-Null

        if ($LASTEXITCODE -ne 0) {
            throw "Owner password secret validation failed."
        }
    }
    finally {
        Pop-Location
    }

    $script:PublicMetadataUrl = "$($script:PublicBaseUrl)/.well-known/oauth-authorization-server"

    Write-Log -Level "OK" -Message "OAuth identity: $($script:PublicBaseUrl)"

    if (Test-Path -LiteralPath $TunnelConfigPath -PathType Leaf) {
        & $CloudflaredPath tunnel --config $TunnelConfigPath ingress validate | Out-Null

        if ($LASTEXITCODE -ne 0) {
            throw "Cloudflare ingress validation failed."
        }

        Write-Log -Level "OK" -Message "Cloudflare ingress configuration is valid."
    }
}

function Stop-ExistingLocalServerForRestart {
    $ProbeTimer = [Diagnostics.Stopwatch]::StartNew()
    $Listener = Get-PortListener -Port $ServerPort
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: restart.Get-PortListener={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if ($null -eq $Listener) {
        return
    }

    $ProbeTimer.Restart()
    $IsLocalMcp = Test-LocalMcp
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: restart.Test-LocalMcp={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if (-not $IsLocalMcp) {
        throw "TCP port $ServerPort is occupied by PID $($Listener.OwningProcess), but it is not Local File MCP."
    }

    $ListenerPid = [int]$Listener.OwningProcess
    $ProbeTimer.Restart()
    $Process = Get-CimInstance Win32_Process -Filter "ProcessId = $ListenerPid" -ErrorAction SilentlyContinue
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: restart.Get-CimInstance={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if ($null -eq $Process) {
        throw "Unable to inspect existing Local File MCP listener PID $ListenerPid."
    }

    $CommandLine = [string]$Process.CommandLine

    if ([string]::IsNullOrWhiteSpace($CommandLine) -or $CommandLine -notlike "*$ServerScript*") {
        throw "TCP port $ServerPort is serving Local File MCP, but PID $ListenerPid does not match the configured server script."
    }

    Write-Log -Level "INFO" -Message "Recycling existing MCP HTTP server PID $ListenerPid before supervisor startup."
    $ProbeTimer.Restart()
    Stop-Process -Id $ListenerPid -Force -ErrorAction Stop
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: restart.Stop-Process={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    $ProbeTimer.Restart()
    $Stopped = Wait-Until -Condition { $null -eq (Get-PortListener -Port $ServerPort) } -TimeoutSeconds 10 -IntervalMilliseconds 250
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: restart.Wait-Port-Release={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if (-not $Stopped) {
        throw "Existing MCP HTTP server PID $ListenerPid did not release TCP port $ServerPort."
    }

    Write-Log -Level "OK" -Message "Existing MCP HTTP server PID $ListenerPid was retired."
}

function Start-LocalServerProcess {
    $ProbeTimer = [Diagnostics.Stopwatch]::StartNew()
    $Listener = Get-PortListener -Port $ServerPort
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: start.Get-PortListener={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if ($null -ne $Listener) {
        $ProbeTimer.Restart()
        $IsLocalMcp = Test-LocalMcp
        $ProbeTimer.Stop()
        Write-Log -Level "INFO" -Message ("Startup timing detail: start.Test-LocalMcp={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

        if (-not $IsLocalMcp) {
            throw "TCP port $ServerPort is occupied by PID $($Listener.OwningProcess), but it is not Local File MCP."
        }
    }

    $ProbeTimer.Restart()
    Rotate-LogFile -Path $ServerStdoutLog
    Rotate-LogFile -Path $ServerStderrLog
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: start.Rotate-Logs={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    $WindowStyle = "Hidden"

    if ($ShowWindows) {
        $WindowStyle = "Normal"
    }

    $Arguments = @("-u", $ServerScript)
    $ProbeTimer.Restart()
    $script:ServerProcess = Start-Process -FilePath $PythonExe -ArgumentList $Arguments -WorkingDirectory $ProjectRoot -WindowStyle $WindowStyle -RedirectStandardOutput $ServerStdoutLog -RedirectStandardError $ServerStderrLog -PassThru
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: start.Start-Process={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    Write-Log -Level "INFO" -Message "Started MCP HTTP server. PID: $($script:ServerProcess.Id)"
}

function Ensure-LocalServer {
    $ProbeTimer = [Diagnostics.Stopwatch]::StartNew()
    $InitiallyHealthy = Test-LocalMcp
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: ensure.Initial-Test-LocalMcp={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if ($InitiallyHealthy) {
        return $true
    }

    if ($null -ne $script:ServerProcess -and -not (Test-ProcessAlive -Process $script:ServerProcess)) {
        $ExitCode = "unknown"

        try {
            $ExitCode = $script:ServerProcess.ExitCode
        }
        catch {
        }

        Write-Log -Level "WARN" -Message "Managed MCP server exited. Exit code: $ExitCode"
        $script:ServerProcess = $null
    }

    if (-not (Test-ProcessAlive -Process $script:ServerProcess)) {
        $ProbeTimer.Restart()
        Start-LocalServerProcess
        $ProbeTimer.Stop()
        Write-Log -Level "INFO" -Message ("Startup timing detail: ensure.Start-LocalServerProcess={0} ms" -f $ProbeTimer.ElapsedMilliseconds)
    }

    $ProbeTimer.Restart()
    $Ready = Wait-Until -Condition { Test-LocalMcp } -TimeoutSeconds $ServerStartupTimeoutSeconds -IntervalMilliseconds 500
    $ProbeTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing detail: ensure.Wait-Local-Health={0} ms" -f $ProbeTimer.ElapsedMilliseconds)

    if ($Ready) {
        Write-Log -Level "OK" -Message "Local MCP endpoint is ready."
        return $true
    }

    Write-Log -Level "ERROR" -Message "Local MCP endpoint did not become healthy within $ServerStartupTimeoutSeconds seconds."
    return $false
}

function Start-CloudflaredFallback {
    if (-not (Test-Path -LiteralPath $TunnelConfigPath -PathType Leaf)) {
        Write-Log -Level "ERROR" -Message "Cannot start fallback Cloudflare connector because the tunnel config is not readable: $TunnelConfigPath"
        return $false
    }

    if (Test-ProcessAlive -Process $script:TunnelProcess) {
        return $true
    }

    Rotate-LogFile -Path $TunnelStdoutLog
    Rotate-LogFile -Path $TunnelStderrLog

    $WindowStyle = "Hidden"

    if ($ShowWindows) {
        $WindowStyle = "Normal"
    }

    $Arguments = @("tunnel", "--protocol", $TunnelProtocol, "--config", $TunnelConfigPath, "run", $TunnelName)
    $script:TunnelProcess = Start-Process -FilePath $CloudflaredPath -ArgumentList $Arguments -WindowStyle $WindowStyle -RedirectStandardOutput $TunnelStdoutLog -RedirectStandardError $TunnelStderrLog -PassThru

    Write-Log -Level "INFO" -Message "Started fallback Cloudflare Named Tunnel process. PID: $($script:TunnelProcess.Id)"
    return $true
}

function Ensure-CloudflaredService {
    $Service = Get-CloudflaredService

    if ($null -eq $Service) {
        Write-Log -Level "WARN" -Message "Cloudflared Windows service is not installed. Falling back to a managed tunnel process."
        return (Start-CloudflaredFallback)
    }

    if ($Service.Status -eq "Running") {
        return $true
    }

    Write-Log -Level "WARN" -Message "Cloudflared Windows service is $($Service.Status). Attempting to start it."

    try {
        Start-Service -Name "Cloudflared" -ErrorAction Stop
        $Service.WaitForStatus([System.ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(15))
        Write-Log -Level "OK" -Message "Cloudflared Windows service started."
        return $true
    }
    catch {
        Write-Log -Level "WARN" -Message "Could not start Cloudflared Windows service: $($_.Exception.Message)"
        return (Start-CloudflaredFallback)
    }
}

function Ensure-PublicTunnel {
    if (Test-PublicMcp) {
        return $true
    }

    $ConnectorReady = Ensure-CloudflaredService

    if (-not $ConnectorReady) {
        return $false
    }

    $Ready = Wait-Until -Condition { Test-PublicMcp } -TimeoutSeconds $TunnelStartupTimeoutSeconds -IntervalMilliseconds 1000

    if ($Ready) {
        Write-Log -Level "OK" -Message "Public MCP endpoint is reachable."
        return $true
    }

    Write-Log -Level "WARN" -Message "Public MCP endpoint is not healthy yet: $($script:PublicMetadataUrl)"
    return $false
}

function Retire-FallbackWhenServiceRecovered {
    if (-not (Test-ProcessAlive -Process $script:TunnelProcess)) {
        return
    }

    $Service = Get-CloudflaredService

    if ($null -eq $Service) {
        return
    }

    if ($Service.Status -ne "Running") {
        return
    }

    Write-Log -Level "INFO" -Message "Cloudflared Windows service is running again. Retiring managed fallback connector."

    $FallbackPid = $script:TunnelProcess.Id

    try {
        Stop-Process -Id $FallbackPid -Force -ErrorAction Stop
    }
    catch {
        Write-Log -Level "WARN" -Message ("Could not stop managed fallback cloudflared PID {0}: {1}" -f $FallbackPid, $_.Exception.Message)
        return
    }

    $script:TunnelProcess = $null
    Start-Sleep -Seconds 5

    if (Test-PublicMcp) {
        Write-Log -Level "OK" -Message "Managed fallback cloudflared PID $FallbackPid was retired; Windows service connectivity remains healthy."
        return
    }

    Write-Log -Level "WARN" -Message "Public connectivity dropped after retiring fallback PID $FallbackPid. Restarting fallback connector."

    $Restarted = Start-CloudflaredFallback

    if (-not $Restarted) {
        Write-Log -Level "ERROR" -Message "Fallback connector could not be restarted after service recovery validation failed."
        return
    }

    $Recovered = Wait-Until -Condition { Test-PublicMcp } -TimeoutSeconds $TunnelStartupTimeoutSeconds -IntervalMilliseconds 1000

    if ($Recovered) {
        Write-Log -Level "OK" -Message "Public connectivity recovered through the fallback connector."
    }
    else {
        Write-Log -Level "ERROR" -Message "Public connectivity did not recover after restarting the fallback connector."
    }
}

function Write-CurrentStatus {
    $LocalHealthy = Test-LocalMcp
    $PublicHealthy = Test-PublicMcp
    $LocalText = "down"
    $PublicText = "down"

    if ($LocalHealthy) {
        $LocalText = "healthy"
    }

    if ($PublicHealthy) {
        $PublicText = "healthy"
    }

    if ($LocalHealthy -and $PublicHealthy) {
        Write-Log -Level "OK" -Message "Status: local=$LocalText, public=$PublicText"
    }
    else {
        Write-Log -Level "WARN" -Message "Status: local=$LocalText, public=$PublicText"
    }

    $script:LastStatusLog = Get-Date
}

function Run-Supervisor {
    $PublicFailures = 0

    Write-Log -Level "INFO" -Message "Supervisor active. Health-check interval: $HealthCheckIntervalSeconds seconds."

    while ($true) {
        Start-Sleep -Seconds $HealthCheckIntervalSeconds

        if (-not (Test-LocalMcp)) {
            Write-Log -Level "WARN" -Message "Local MCP health check failed. Attempting recovery."

            try {
                Ensure-LocalServer | Out-Null
            }
            catch {
                Write-Log -Level "ERROR" -Message "Local MCP recovery failed: $($_.Exception.Message)"
            }
        }

        if (Test-PublicMcp) {
            if ($PublicFailures -gt 0) {
                Write-Log -Level "OK" -Message "Public MCP connectivity recovered."
            }

            $PublicFailures = 0
            Retire-FallbackWhenServiceRecovered
        }
        else {
            $PublicFailures = $PublicFailures + 1
            Write-Log -Level "WARN" -Message "Public health check failed ($PublicFailures/$PublicFailureThreshold)."

            if ($PublicFailures -ge $PublicFailureThreshold) {
                try {
                    $Recovered = Ensure-PublicTunnel

                    if ($Recovered) {
                        $PublicFailures = 0
                    }
                }
                catch {
                    Write-Log -Level "ERROR" -Message "Tunnel recovery failed: $($_.Exception.Message)"
                }
            }
        }

        $MinutesSinceStatus = ((Get-Date) - $script:LastStatusLog).TotalMinutes

        if ($MinutesSinceStatus -ge $StatusLogIntervalMinutes) {
            Write-CurrentStatus
        }
    }
}

try {
    if (-not (Enter-SupervisorLock)) {
        exit 0
    }

    Write-Log -Level "INFO" -Message "============================================"
    Write-Log -Level "INFO" -Message "Local File MCP V1 unified startup beginning."
    Write-Log -Level "INFO" -Message "Project root: $ProjectRoot"

    Initialize-Configuration

    if (-not $Once) {
        $StageTimer = [Diagnostics.Stopwatch]::StartNew()
        Stop-ExistingLocalServerForRestart
        $StageTimer.Stop()
        Write-Log -Level "INFO" -Message ("Startup timing: Stop-ExistingLocalServerForRestart={0} ms" -f $StageTimer.ElapsedMilliseconds)
    }

    $StageTimer = [Diagnostics.Stopwatch]::StartNew()
    $LocalReady = Ensure-LocalServer
    $StageTimer.Stop()
    Write-Log -Level "INFO" -Message ("Startup timing: Ensure-LocalServer={0} ms" -f $StageTimer.ElapsedMilliseconds)

    if (-not $LocalReady) {
        throw "Local MCP server failed its startup health check."
    }

    $PublicReady = Ensure-PublicTunnel

    if (-not $PublicReady) {
        Write-Log -Level "WARN" -Message "Local MCP is ready but the public tunnel is degraded. The supervisor will keep retrying."
    }

    Write-Log -Level "INFO" -Message "MCP endpoint: $($script:PublicBaseUrl)/mcp"
    Write-Log -Level "INFO" -Message "OAuth metadata: $($script:PublicMetadataUrl)"
    Write-CurrentStatus

    if ($Once) {
        if ($LocalReady -and $PublicReady) {
            exit 0
        }

        exit 2
    }

    Run-Supervisor
}
catch {
    Write-Log -Level "ERROR" -Message "Startup/supervisor fatal error: $($_.Exception.Message)"
    exit 1
}
finally {
    Exit-SupervisorLock
}
