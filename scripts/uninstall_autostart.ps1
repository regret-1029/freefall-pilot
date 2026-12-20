$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "FreefallPilot" -Confirm:$false
Unregister-ScheduledTask -TaskName "VoiceAILauncher" -Confirm:$false
Write-Host "Removed FreefallPilot and VoiceAILauncher scheduled tasks (if present)."
