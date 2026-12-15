# Windows のタスクスケジューラに登録する（常時起動マシンが Windows の場合）
# 使い方: PowerShell をこのフォルダで開いて  .\register_task_windows.ps1
# ログオンしていなくても実行されます（S4U）。

param([switch]$Full)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "仮想環境が見つかりません: $Python （README の手順で作成してください）" }

$Action = New-ScheduledTaskAction -Execute $Python -Argument "-m kitportal run" -WorkingDirectory $ProjectDir
# 毎日 9:00〜9:05 ごろ（明日締切の課題を前日の朝に知らせる）
# NOTIFY_MODE=full で1日2回にしたいときは "-Full" を付けて実行: .\register_task_windows.ps1 -Full
if ($Full) {
    $Triggers = @(
        (New-ScheduledTaskTrigger -Daily -At "07:30" -RandomDelay (New-TimeSpan -Minutes 10)),
        (New-ScheduledTaskTrigger -Daily -At "19:30" -RandomDelay (New-TimeSpan -Minutes 10))
    )
} else {
    $Triggers = @(New-ScheduledTaskTrigger -Daily -At "09:00" -RandomDelay (New-TimeSpan -Minutes 5))
}
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited

Register-ScheduledTask -TaskName "KITPortalNotifier" -Action $Action -Trigger $Triggers `
    -Settings $Settings -Principal $Principal -Description "KIT 学生ポータルの課題通知" -Force | Out-Null

Write-Host "登録しました。今すぐ試すには: Start-ScheduledTask -TaskName KITPortalNotifier"
