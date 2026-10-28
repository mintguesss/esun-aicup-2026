# Live dashboard (agent/live.py): runs at logon and every 10 minutes (exits at once if already running),
# listens on 127.0.0.1:8790 only; `tailscale serve` exposes it to devices in the tailnet (HTTPS, no firewall rule).
$root = Split-Path $PSScriptRoot -Parent
$a = New-ScheduledTaskAction -Execute "$root\.venv\Scripts\pythonw.exe" -Argument "-m agent.live" -WorkingDirectory $root
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 10)
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 -MultipleInstances IgnoreNew
$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
Register-ScheduledTask -TaskName "Live-dashboard" -Action $a -Trigger @($t1, $t2) -Settings $s -Principal $p -Force | Out-Null
Start-ScheduledTask -TaskName "Live-dashboard"
& "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=8791 http://127.0.0.1:8790
& "C:\Program Files\Tailscale\tailscale.exe" serve status
