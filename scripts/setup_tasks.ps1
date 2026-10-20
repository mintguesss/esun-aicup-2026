# Re-create all Windows Task Scheduler jobs for the AI CUP agent on this machine.
# Usage (PowerShell, in the project folder):  powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1
# Safe to run more than once (existing tasks are replaced). Tasks whose dates have passed are skipped.

$root = Split-Path -Parent $PSScriptRoot
$bat = Join-Path $root "scripts\daily.bat"
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$now = Get-Date

function Add-Task($name, $arg, $triggers) {
    $future = @($triggers | Where-Object { -not $_.EndBoundary -or [datetime]$_.EndBoundary -gt $now })
    if ($future.Count -eq 0) { Write-Host "skip $name (dates passed)"; return }
    if ($arg) { $act = New-ScheduledTaskAction -Execute $bat -Argument $arg }
    else { $act = New-ScheduledTaskAction -Execute $bat }
    Register-ScheduledTask -TaskName $name -Action $act -Trigger $future -Settings $set -Force | Out-Null
    Write-Host "ok   $name"
}

function Once($at) {
    $t = New-ScheduledTaskTrigger -Once -At $at
    $t.EndBoundary = ([datetime]$at).AddHours(2).ToString("s")
    return $t
}

# Rehearsal before the competition: settle at real VWAP, full D-Plan flow (Mon-Fri 19:45, 10/19 - 10/23)
$t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "2026-10-19T19:45:00"
$t.EndBoundary = "2026-10-24T00:00:00"
Add-Task "AICUP-rehearsal" "--rehearsal" @($t)
Unregister-ScheduledTask -TaskName "AICUP-daily" -Confirm:$false -ErrorAction SilentlyContinue

# Day 1: build the D-Plan early, then push the file to the phone
Add-Task "AICUP-day1-build" "--day1-build" @((Once "2026-10-23T20:30:00"), (Once "2026-10-24T10:00:00"))
Add-Task "AICUP-day1-push" "--day1-push" @((Once "2026-10-25T19:35:00"), (Once "2026-10-26T06:30:00"))

# Competition: find the DataPack and build the D-Plan (Sun-Thu 19:40, Mon-Fri 07:30)
$e = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday,Monday,Tuesday,Wednesday,Thursday -At "2026-10-25T19:40:00"
$m = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "2026-10-26T07:30:00"
$e.EndBoundary = "2026-11-28T00:00:00"; $m.EndBoundary = "2026-11-28T00:00:00"
Add-Task "AICUP-dplan" "--dplan" @($e, $m)

# Strategy PDF to the phone/tablet on the first upload day (10/21), again on 10/24
Add-Task "AICUP-pdf-push" "--push-prospectus" @((Once "2026-10-21T07:30:00"), (Once "2026-10-24T09:00:00"))

# Market open: portfolio's live move vs 0050, proves the computer is alive (Mon-Fri 09:10)
$o = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "2026-10-19T09:10:00"
$o.EndBoundary = "2026-11-28T00:00:00"
Add-Task "AICUP-open" "--open" @($o)

# Heartbeat: "computer OK" push every evening before the submission window (Sun-Thu 18:45)
$h = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday,Monday,Tuesday,Wednesday,Thursday -At "2026-10-19T18:45:00"
$h.EndBoundary = "2026-11-28T00:00:00"
Add-Task "AICUP-health" "--health" @($h)

# Inbox: a DataPack shared from the tablet to the ntfy "<topic>-in" channel (every 10 min, 19:00 -> 08:50)
$i = New-ScheduledTaskTrigger -Daily -At "2026-10-25T19:00:00"
$i.Repetition = (New-ScheduledTaskTrigger -Once -At "2026-10-25T19:00:00" -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 13 -Minutes 50)).Repetition
$i.EndBoundary = "2026-11-28T00:00:00"
Add-Task "AICUP-inbox" "--inbox" @($i)

# Claude App watchdog: an auto-update can close the app without reopening it, which cuts Remote Control.
# Every 10 min (and at logon) reopen it if it is not running. Interactive on purpose (it is a desktop app),
# and not named AICUP-* so run_without_login does not switch it to background logon.
$wa = New-ScheduledTaskAction -Execute "wscript.exe" -Argument ('//B "' + (Join-Path $root "scripts\claude_watchdog.vbs") + '"')
$wt1 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 10)
$wt2 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$ws = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
$wp = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "Claude-App-watchdog" -Action $wa -Trigger $wt1,$wt2 -Settings $ws -Principal $wp -Force | Out-Null

Get-ScheduledTask -TaskName "AICUP-*" | ForEach-Object {
    "{0,-18} next {1}" -f $_.TaskName, ($_ | Get-ScheduledTaskInfo).NextRunTime
}
if (-not (Select-String -Path (Join-Path $root ".env") -Pattern "^AICUP_NTFY_TOPIC=\S" -Quiet -ErrorAction SilentlyContinue)) {
    Write-Warning "AICUP_NTFY_TOPIC is not set in .env: phone notifications will not work (copy .env.example to .env and fill it in)"
}
Write-Host ""
Write-Host "Reminder: tasks were re-created. Double-click scripts
un_without_login.bat again so they run even when nobody is logged on."
