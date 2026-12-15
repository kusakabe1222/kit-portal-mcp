# リモート MCP サーバー（HTTP）を、Windows の起動時に自動で動かすよう登録する
# 使い方: 管理者として開いた PowerShell で
#   Set-ExecutionPolicy -Scope Process Bypass -Force
#   .\deploy\register_mcp_http_windows.ps1
# ログオンしていなくても動きます（S4U）。止まったら1分後に自動で再起動します。

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectDir
$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "仮想環境が見つかりません: $Python （先に install_windows.ps1 を実行してください）" }

# ---- fastmcp（MCP サーバー用のライブラリ）
& $Python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('fastmcp') else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "MCP サーバー用のライブラリを入れます..."
    & $Python -m pip install -q -r requirements-mcp.txt
    if ($LASTEXITCODE -ne 0) { throw "fastmcp を入れられませんでした" }
}

# ---- 認証の方式（GOOGLE_CLIENT_ID があれば Google ログイン方式）
$EnvText = Get-Content .env -Raw -Encoding UTF8
$Google = ($EnvText -match "(?m)^MCP_AUTH=google") -or (($EnvText -match "(?m)^GOOGLE_CLIENT_ID=\S+") -and ($EnvText -notmatch "(?m)^MCP_AUTH=secret"))

# ---- 秘密の文字列（秘密の URL 方式のときだけ使う）
if (-not $Google -and $EnvText -notmatch "(?m)^MCP_URL_SECRET=\S{24,}") {
    & $Python -m kitportal new-secret | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "MCP_URL_SECRET を作れませんでした" }
    $EnvText = Get-Content .env -Raw -Encoding UTF8
}
$Secret = ([regex]::Match($EnvText, "(?m)^MCP_URL_SECRET=(\S+)")).Groups[1].Value
$PortMatch = [regex]::Match($EnvText, "(?m)^MCP_PORT=(\d+)")
$Port = if ($PortMatch.Success) { $PortMatch.Groups[1].Value } else { "8787" }

# ---- タスク登録
$Action = New-ScheduledTaskAction -Execute $Python -Argument "mcp_server.py --http" -WorkingDirectory $ProjectDir
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited

Register-ScheduledTask -TaskName "KITPortalMCP" -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Description "KIT 学生ポータル MCP サーバー（HTTP）" -Force | Out-Null
Stop-ScheduledTask -TaskName "KITPortalMCP" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName "KITPortalMCP"
Write-Host "登録して起動しました。応答を確認します..."

# ---- 手元で応答を確認
$Body = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"check","version":"1"}}}'
$ok = $false
for ($i = 0; $i -lt 10 -and -not $ok; $i++) {
    Start-Sleep -Seconds 2
    try {
        if ($Google) {
            # Google ログイン方式：ログインなしの要求は 401 になるのが正しい。認証情報の公開ページで生存確認する
            $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/.well-known/oauth-protected-resource/mcp"
        } else {
            $r = Invoke-WebRequest -UseBasicParsing -Method Post -Uri "http://127.0.0.1:$Port/$Secret/mcp" `
                -ContentType "application/json" -Headers @{ Accept = "application/json, text/event-stream" } -Body $Body
        }
        if ($r.StatusCode -eq 200) { $ok = $true }
    } catch { }
}
if ($ok) {
    Write-Host "OK: MCP サーバーが http://127.0.0.1:$Port で応答しています" -ForegroundColor Green
} else {
    Write-Host "応答がありません。data\mcp-http.log を確認してください" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "次に、管理者のコマンドで Tailscale Funnel を有効にします（README 参照）:"
Write-Host "  tailscale funnel --bg $Port"
& $Python -m kitportal mcp-url
