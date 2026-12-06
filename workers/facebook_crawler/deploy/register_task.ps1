<#
Tao lich chay crawler moi ngay mot lan bang Task Scheduler (khong can quyen Administrator).
  powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\register_task.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\register_task.ps1 -At 06:40
  powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\register_task.ps1 -Docker
    (-Docker: goi "docker compose run --rm crawler" thay vi Python tren may; can Docker Desktop dang chay)

Task chay "chi khi user dang dang nhap" (LogonType Interactive): Chromium can man hinh nen de mo cua so.
Khoa man hinh (Win+L) van chay duoc; Sign out thi khong.
Go lich:  Unregister-ScheduledTask -TaskName 'CampusQuest Facebook Crawler' -Confirm:$false
#>
param(
    [string] $At = '07:10',
    [string] $TaskName = 'CampusQuest Facebook Crawler',
    [switch] $Docker
)
$ErrorActionPreference = 'Stop'
$Script = Join-Path $PSScriptRoot 'run_daily.ps1'
$Crawler = Split-Path -Parent $PSScriptRoot

if ($Docker) {
    # Log nam trong docker-data\output\_cron_logs\ (run_daily.sh chay ben trong container)
    $Compose = Join-Path $Crawler 'docker-compose.yml'
    $Action = New-ScheduledTaskAction -Execute 'docker.exe' `
        -Argument "compose -f `"$Compose`" run --rm crawler" -WorkingDirectory $Crawler
} else {
    $Action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`"" `
        -WorkingDirectory $Crawler
}
$Trigger = New-ScheduledTaskTrigger -Daily -At $At
$Principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal `
    -Settings $Settings -Description 'Cao fanpage trong pages.txt va gui len CampusQuest (workers/facebook_crawler)' -Force | Out-Null
Write-Host "Da tao lich '$TaskName' luc $At moi ngay. Chay thu ngay: Start-ScheduledTask -TaskName '$TaskName'"
