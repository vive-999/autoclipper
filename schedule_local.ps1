# Creates a Windows scheduled task that runs AutoClipper 6 times a day on this PC.
# Run ONCE in PowerShell inside the autoclipper folder:   .\schedule_local.ps1
# Remove it later with:   Unregister-ScheduledTask -TaskName AutoClipper -Confirm:$false

$ErrorActionPreference = "Stop"
$folder = $PSScriptRoot
$script = Join-Path $folder "run_local.ps1"
$log    = Join-Path $folder "autoclipper_log.txt"
$times  = @("09:37", "12:37", "15:37", "18:37", "20:37", "22:37")   # IST, your PC's clock

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -Command `"& '$script' *>> '$log'`"" `
  -WorkingDirectory $folder
$triggers = $times | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "AutoClipper" -Action $action -Trigger $triggers `
  -Settings $settings -Description "Posts AutoClipper Shorts 6x a day" -Force | Out-Null

Write-Host "Scheduled! AutoClipper will run at: $($times -join ', ')" -ForegroundColor Green
Write-Host "Log file: $log"
Write-Host "Test it now with:  Start-ScheduledTask -TaskName AutoClipper"
Write-Host "Your PC must be on (or asleep, it will wake) and you must be logged in."
