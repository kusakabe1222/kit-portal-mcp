# 家の常時起動マシン（Windows）へのセットアップ
#
#   PowerShell をこのフォルダで開いて:
#     Set-ExecutionPolicy -Scope Process Bypass
#     .\install_windows.ps1            … 環境づくり（.env はこのあと自分で編集）
#     .\install_windows.ps1 -Check     … .env を書いたあと、ログインと LINE を確認
#   自動実行の登録は、管理者の PowerShell で .\register_task_windows.ps1

param([switch]$Check)

$ErrorActionPreference = "Stop"
$Dir = Split-Path -Parent $PSScriptRoot
Set-Location $Dir
$VenvPy = Join-Path $Dir ".venv\Scripts\python.exe"

function Say($t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Run($exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "失敗しました: $exe $($argv -join ' ')" }
}

if ($Check) {
    Say "ログインして通知文を作れるか確認（送信はしません）"
    Run $VenvPy @("-m", "kitportal", "run", "--dry-run")
    $envText = Get-Content .env -Raw
    if ($envText -match "(?m)^LINE_CHANNEL_ACCESS_TOKEN=.+" -and $envText -match "(?m)^LINE_USER_ID=U") {
        Say "LINE にテスト送信"
        Run $VenvPy @("-m", "kitportal", "test-line")
    } else {
        Write-Host "LINE の設定がまだです（README の「LINE の準備」）" -ForegroundColor Yellow
    }
    Say "OK。管理者の PowerShell で deploy\register_task_windows.ps1 を実行すると自動実行が始まります"
    exit 0
}

Say "セットアップ先: $Dir"

# ---- Python
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $PyExe = "py"; $PyArgs = @("-3") } else { $PyExe = "python"; $PyArgs = @() }
& $PyExe @PyArgs -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if ($LASTEXITCODE -ne 0) { throw "Python 3.10 以上が必要です（https://www.python.org/ から入れてください）" }

# ---- 仮想環境とライブラリ
Say "仮想環境とライブラリ"
if (-not (Test-Path $VenvPy)) { Run $PyExe ($PyArgs + @("-m", "venv", ".venv")) }
Run $VenvPy @("-m", "pip", "install", "-q", "--upgrade", "pip")
Run $VenvPy @("-m", "pip", "install", "-q", "-r", "requirements.txt")

# ---- Chromium
Say "ブラウザ（Chromium）"
Run $VenvPy @("-m", "playwright", "install", "chromium")

# ---- .env（自分だけが読めるようにする）
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    Write-Host ".env を作りました（このあと編集が必要）"
}
icacls .env /inheritance:r /grant:r "$($env:USERNAME):(M)" | Out-Null

# ---- 自己テスト
Say "自己テスト"
Run $VenvPy @("tests\test_parsers.py")

Say "次にやること"
Write-Host "1. .env を編集:  notepad $Dir\.env  （学籍番号・パスワード・LINE の2項目）"
Write-Host "2. 確認:  .\deploy\install_windows.ps1 -Check"
Write-Host "3. 管理者の PowerShell で自動実行を登録:  .\deploy\register_task_windows.ps1"
