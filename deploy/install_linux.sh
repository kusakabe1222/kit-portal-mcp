#!/usr/bin/env bash
# 家の常時起動マシン（Linux / Raspberry Pi）へのセットアップ
#
#   1回目:  bash deploy/install_linux.sh            … 環境づくり（.env はこのあと自分で編集）
#   2回目:  bash deploy/install_linux.sh --enable   … 動作確認して、1日2回の自動実行を有効化
#
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"
PY="${PYTHON:-python3}"
VENV_PY="$DIR/.venv/bin/python"

say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33m⚠ %s\033[0m\n' "$*"; }
die()  { printf '\033[31m✖ %s\033[0m\n' "$*"; exit 1; }

env_ready() {
  [ -f .env ] || return 1
  grep -qE '^KIT_ID=[0-9A-Za-z]{7}[[:space:]]*$' .env || return 1
  grep -qE '^KIT_PASSWORD=.+' .env && ! grep -qE '^KIT_PASSWORD=パスワード' .env
}

enable_timer() {
  env_ready || die ".env の KIT_ID（7桁）と KIT_PASSWORD を先に書いてください: nano $DIR/.env"
  say "ログインして通知文を作れるか確認（送信はしません）"
  "$VENV_PY" -m kitportal run --dry-run || die "確認に失敗しました。data/kitportal.log を見てください"

  if grep -qE '^LINE_CHANNEL_ACCESS_TOKEN=.+' .env && grep -qE '^LINE_USER_ID=U' .env; then
    say "LINE にテスト送信"
    "$VENV_PY" -m kitportal test-line || die "LINE に送れませんでした。トークンとユーザーIDを確認してください"
  else
    warn "LINE の設定がまだなので、通知はログに出るだけになります（README の「LINE の準備」）"
  fi

  say "ログインしていなくても動くようにする（sudo のパスワードを聞かれます）"
  sudo loginctl enable-linger "$USER"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  systemctl --user daemon-reload
  systemctl --user enable --now kitportal.timer
  say "完了。次の実行予定:"
  systemctl --user list-timers kitportal.timer --no-pager || true
  echo
  echo "ログ: journalctl --user -u kitportal.service -n 50   /   $DIR/data/kitportal.log"
}

if [ "${1:-}" = "--enable" ]; then
  enable_timer
  exit 0
fi

say "セットアップ先: $DIR"

# ---- Python
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python 3.10 以上が必要です（今: $("$PY" --version 2>&1)）"
"$PY" -c 'import venv, ensurepip' 2>/dev/null \
  || die "venv がありません。次を実行してからやり直してください: sudo apt install -y python3-venv"

# ---- 仮想環境とライブラリ
say "仮想環境とライブラリ"
[ -x "$VENV_PY" ] || "$PY" -m venv .venv
"$VENV_PY" -m pip install -q --upgrade pip
"$VENV_PY" -m pip install -q -r requirements.txt

# ---- .env
if [ ! -f .env ]; then
  cp .env.example .env
  echo ".env を作りました（このあと編集が必要）"
fi
chmod 600 .env

# ---- Chromium
say "ブラウザ（Chromium）"
if grep -qE '^CHROMIUM_PATH=.+' .env; then
  echo "既存の CHROMIUM_PATH を使います: $(grep -E '^CHROMIUM_PATH=' .env | cut -d= -f2-)"
elif "$VENV_PY" -m playwright install --with-deps chromium; then
  echo "Playwright の Chromium を入れました"
else
  warn "Playwright の Chromium を入れられませんでした。OS の Chromium を使います"
  command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1 \
    || sudo apt-get install -y chromium || sudo apt-get install -y chromium-browser
  CHROME="$(command -v chromium || command -v chromium-browser || true)"
  [ -n "$CHROME" ] || die "Chromium が見つかりません。sudo apt install chromium を試してください"
  sed -i "s#^CHROMIUM_PATH=.*#CHROMIUM_PATH=$CHROME#" .env
  grep -qE '^CHROMIUM_PATH=' .env || echo "CHROMIUM_PATH=$CHROME" >> .env
  echo "CHROMIUM_PATH=$CHROME を .env に書きました"
fi

# ---- 自己テスト（ネット接続なし）
say "自己テスト"
"$VENV_PY" tests/test_parsers.py >/dev/null && echo "OK"

# ---- systemd（有効化は --enable で）
say "自動実行の設定ファイルを配置"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR"
sed "s#%h/kit-portal-notifier#$DIR#g" deploy/kitportal.service > "$UNIT_DIR/kitportal.service"
cp deploy/kitportal.timer "$UNIT_DIR/kitportal.timer"
echo "$UNIT_DIR に置きました"

# ---- タイムゾーン
TZ_NOW="$(timedatectl show -p Timezone --value 2>/dev/null || echo unknown)"
if [ "$TZ_NOW" != "Asia/Tokyo" ]; then
  warn "タイムゾーンが $TZ_NOW です。日本時間にするには: sudo timedatectl set-timezone Asia/Tokyo"
fi

say "次にやること"
cat <<EOF
1. .env を編集:  nano $DIR/.env
   （学籍番号・パスワード・LINE の2項目）
2. 確認して自動実行を有効化:  bash $DIR/deploy/install_linux.sh --enable
EOF
