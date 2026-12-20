param(
    [switch]$Lan,
    [switch]$Tunnel,
    [switch]$OpenPair,
    [int]$Port = 8790,
    [int]$BrainPort = 8769,
    [string]$Provider = ""
)

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    Write-Error "Virtualenv not found at $Py. Run: uv venv --python 3.11; uv pip install --python .venv\Scripts\python.exe -e '.[dev]'"
    exit 1
}

$ArgsList = @("-m", "pilot.cli", "serve", "--port", "$Port", "--brain-port", "$BrainPort")
if ($Lan) { $ArgsList += "--lan" }
if ($Tunnel) { $ArgsList += "--tunnel" }
if ($OpenPair) { $ArgsList += "--open-pair" }
if ($Provider) { $ArgsList += @("--provider", $Provider) }

& $Py @ArgsList
