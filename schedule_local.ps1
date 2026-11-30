# Creates a Windows scheduled task that checks links.txt every 4 hours on this PC.
# Run ONCE in PowerShell inside the autoclipper folder:   .\schedule_local.ps1
# Remove it later with:   Unregister-ScheduledTask -TaskName AutoClipper -Confirm:$false

$ErrorActionPreference = "Stop"
$folder = $PSScriptRoot
$script = Join-Path $folder "run_local.ps1"
$log    = Join-Path $folder "autoclipper_log.txt"
$times  = @("00:20", "04:20", "08:20", "12:20", "16:20", "20:20")   # every 4 hours, your PC's clock

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -Command `"& '$script' queue *>> '$log'`"" `
  -WorkingDirectory $folder
$triggers = $times | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "AutoClipper" -Action $action -Trigger $triggers `
  -Settings $settings -Description "AutoClipper: process links.txt every 4 hours" -Force | Out-Null

Write-Host "Scheduled! AutoClipper checks links.txt at: $($times -join ', ')" -ForegroundColor Green
Write-Host "Log file: $log"
Write-Host "Test it now with:  Start-ScheduledTask -TaskName AutoClipper"
Write-Host "Your PC must be on or asleep (it will wake) and you must be logged in."
