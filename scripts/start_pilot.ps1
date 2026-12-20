<#
.SYNOPSIS
    Launch or inspect Freefall Pilot on Windows (interactive desktop session).

.EXAMPLE
    .\scripts\start_pilot.ps1 -Check
    .\scripts\start_pilot.ps1 -Setup
    .\scripts\start_pilot.ps1 -Lan -OpenPair
    .\scripts\start_pilot.ps1 -Lan -OpenPair -NoBrain
#>
param(
    [switch]$Lan,
    [switch]$Tunnel,
    [switch]$OpenPair,
    [switch]$NoBrain,
    [switch]$Check,
    [switch]$Setup,
    [int]$Port = 8790,
    [int]$BrainPort = 8769,
    [string]$Provider = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Resolve-PilotRunner {
    $venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        return @{ Kind = "python"; Path = $venvPy }
    }
    $cliCmd = Get-Command "freefall-pilot" -ErrorAction SilentlyContinue
    if ($cliCmd) {
        return @{ Kind = "cli"; Path = $cliCmd.Source }
    }
    $pyCmd = Get-Command "python" -ErrorAction SilentlyContinue
    if ($pyCmd) {
        & $pyCmd.Source -c "import pilot" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @{ Kind = "python"; Path = $pyCmd.Source }
        }
    }
    Write-Host ""
    Write-Host "Freefall Pilot runtime not found." -ForegroundColor Red
    Write-Host "Quick install from source:" -ForegroundColor Yellow
    Write-Host "  py -3.11 -m venv .venv"
    Write-Host "  .\.venv\Scripts\pip.exe install -e '.[dev]'"
    exit 1
}

function Invoke-Pilot {
    param([hashtable]$Runner, [string[]]$CliArgs)
    if ($Runner.Kind -eq "cli") {
        & $Runner.Path @CliArgs
    } else {
        & $Runner.Path -m pilot.cli @CliArgs
    }
}

$Runner = Resolve-PilotRunner

if ($Setup) {
    Write-Host "=== Freefall Pilot Interactive Setup ===" -ForegroundColor Cyan
    $wd = Read-Host "Enter allowed project directory for Codex (leave blank to skip)"
    if ($wd -and $wd.Trim()) {
        Invoke-Pilot -Runner $Runner -CliArgs @("set-workdir", $wd.Trim())
    }
    $wantPin = Read-Host "Configure a 4-32 char safety PIN for high-risk confirmations? [Y/n]"
    if ($wantPin -eq "" -or $wantPin.Trim().ToLower() -eq "y") {
        Invoke-Pilot -Runner $Runner -CliArgs @("set-pin")
    }
    Write-Host ""
    Write-Host "Setup complete. Next run:" -ForegroundColor Green
    Write-Host "  .\scripts\start_pilot.ps1 -Lan -OpenPair"
    exit 0
}

if ($Check) {
    Write-Host "=== Freefall Pilot Environment Check ===" -ForegroundColor Cyan
    Invoke-Pilot -Runner $Runner -CliArgs @("--version")
    $jsonOut = Invoke-Pilot -Runner $Runner -CliArgs @("info")
    $jsonOut
    exit $LASTEXITCODE
}

$ArgsList = @("serve", "--port", "$Port", "--brain-port", "$BrainPort")
if ($Lan) { $ArgsList += "--lan" }
if ($Tunnel) { $ArgsList += "--tunnel" }
if ($OpenPair) { $ArgsList += "--open-pair" }
if ($NoBrain) { $ArgsList += "--no-brain" }
if ($Provider) { $ArgsList += @("--provider", $Provider) }

Write-Host "=== Starting Freefall Pilot ===" -ForegroundColor Cyan
Write-Host ("  Pair page : http://127.0.0.1:{0}/pair" -f $Port) -ForegroundColor Green
if ($Lan) {
    Write-Host ("  LAN bind  : 0.0.0.0:{0} (allow TCP {0} on Private network firewall if prompted)" -f $Port) -ForegroundColor Yellow
}
if ($NoBrain) {
    Write-Host "  Freefall  : disabled (--no-brain); Codex / Antigravity / Window Relay / Touch still active" -ForegroundColor DarkGray
}
Write-Host ""

Invoke-Pilot -Runner $Runner -CliArgs $ArgsList
