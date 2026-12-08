# KPEC daily collection - Windows Task Scheduler registration
# Run once in Windows PowerShell (no admin needed):
#   powershell -ExecutionPolicy Bypass -File "\\wsl$\Ubuntu-22.04\home\jh\vscode\press_ethics_collect\register_task.ps1"
# Every day at 06:10 -> WSL run_daily.sh (yesterday + missed days, keep 30 days)
#  - PC off/asleep at 06:10: runs as soon as possible after boot/logon (StartWhenAvailable)
#  - Wakes PC from sleep if "Allow wake timers" is enabled in power options (WakeToRun)
#  - Runs while the user is logged on (lock screen is fine). Window is hidden.

$TaskName = "KPEC-daily-collect"
$Distro   = "Ubuntu-22.04"
$User     = "jh"
$Script   = "/home/jh/vscode/press_ethics_collect/run_daily.sh"
$At       = "06:10"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -WindowStyle Hidden -Command `"wsl.exe -d $Distro -u $User -e $Script`""
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Hours 8) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force `
  -Description "KPEC press ethics: collect yesterday's articles (WSL run_daily.sh)" | Out-Null

Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo | Format-List TaskName, NextRunTime, LastRunTime, LastTaskResult
Write-Host "Registered. Test now:  Start-ScheduledTask -TaskName $TaskName"
Write-Host "Remove:               Unregister-ScheduledTask -TaskName $TaskName -Confirm:`$false"
