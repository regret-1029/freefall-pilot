<#
.SYNOPSIS
    Register user-logon scheduled tasks for freefall-pilot and voice-ai-launcher.
    NEVER installs as a Windows Service (Session 0 has no interactive desktop, causing
    screen capture to fail and Freefall MCP to fall back to dry-run).
#>
param(
    [switch]$IncludeVoiceLauncher,
    [switch]$Lan
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$StartScript = Join-Path $RepoRoot "scripts\start_pilot.ps1"
$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$ArgStr = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$StartScript`""
if ($Lan) { $ArgStr += " -Lan" }

$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ArgStr -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "FreefallPilot" -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Write-Host "Registered user-logon task: FreefallPilot (Interactive session, NOT Windows Service)"

if ($IncludeVoiceLauncher) {
    $VlDir = Join-Path $env:USERPROFILE ".voice-ai-launcher"
    $VlVbs = Join-Path $VlDir "start_silent.vbs"
    if (Test-Path $VlVbs) {
        $VlAction = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$VlVbs`"" -WorkingDirectory $VlDir
        Register-ScheduledTask -TaskName "VoiceAILauncher" -Action $VlAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
        Write-Host "Registered user-logon task: VoiceAILauncher"
    } else {
        Write-Warning "Voice launcher script not found at $VlVbs"
    }
}

Write-Host ""
Write-Host "NOTE: After a PC reboot, tasks start ONLY after interactive user logon."
Write-Host "      Unattended reboot without logon leaves the desktop unavailable by design."
