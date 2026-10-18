# Make every AICUP-* scheduled task run even when nobody is logged on (e.g. after a power cut or a Windows restart).
# Windows needs your login password for this. It is typed here, passed to Task Scheduler, and not saved anywhere else.
# Run again after scripts\setup_tasks.ps1 (re-creating the tasks resets this option).

$user = "$env:USERDOMAIN\$env:USERNAME"
$tasks = Get-ScheduledTask -TaskName "AICUP-*" -ErrorAction SilentlyContinue
if (-not $tasks) { Write-Host "No AICUP-* tasks found. Run scripts\setup_tasks.ps1 first."; exit 1 }
Write-Host "Account: $user"
Write-Host "If you sign in with a PIN or Windows Hello, use your Windows/Microsoft account PASSWORD (not the PIN)."
$sec = Read-Host "Password (hidden)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
$pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
$ok = 0
foreach ($t in $tasks) {
    try {
        Set-ScheduledTask -TaskName $t.TaskName -User $user -Password $pw -ErrorAction Stop | Out-Null
        Write-Host "ok    $($t.TaskName)"
        $ok++
    } catch {
        Write-Host "FAIL  $($t.TaskName): $($_.Exception.Message)"
    }
}
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
$pw = $null
Write-Host ""
if ($ok -eq $tasks.Count) {
    Write-Host "Done: all $ok tasks will run even when nobody is logged on."
} else {
    Write-Host "Some tasks failed. Most common cause: wrong password. Run this again."
}
