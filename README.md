# KIT 学生ポータル MCP サーバー ＋ 課題通知

金沢工業大学（KIT）の学生ポータル（KITナビ「課題状況照会」・eシラバス）を、家の常時起動マシンから自動で確認するツールです。

- **LINE 通知**：毎朝9時ごろ、明日が締切でまだ出していない課題を LINE に1通送ります。
- **Claude から使う（MCP サーバー）**：claude.ai・Claude Duet・Claude デスクトップから「今週出す課題は？」「未読の授業連絡は？」のように聞けます。
- **Claude から提出する**：自分で「提出ボックス」に入れたファイルを、Claude に頼んでレポート課題に提出できます。

> 大学公式のツールではありません。学生が自分のアカウントのためだけに作ったものです。利用は大学の情報システム利用規程の範囲で、自分のアカウントだけにしてください。

## 全体の構成

```mermaid
flowchart TB
    C["claude.ai / Claude Duet"]
    G["Google ログイン<br/>（メールアドレスの確認だけ）"]
    T["Tailscale Funnel<br/>https://〈マシン名〉.ts.net/mcp"]
    subgraph HOME["家の常時起動マシン（Windows / Linux）"]
        M["KITPortalMCP<br/>mcp_server.py --http（常駐）"]
        N["KITPortalNotifier<br/>python -m kitportal run（毎朝9時）"]
        D[("data/ と提出ボックス<br/>記録・ログ・提出ファイル")]
        P["Playwright + Chromium<br/>（画面なし）"]
    end
    L["LINE（スマホに通知）"]
    K["KIT 学生ポータル<br/>課題状況照会・eシラバス"]
    X["Claude デスクトップ<br/>mcp_server.py（stdio）"]

    C -->|HTTPS| T --> M
    C -.->|OAuth| G
    M --> P
    N --> P
    M --- D
    N --- D
    P --> K
    N -->|締切の通知| L
    M -->|確認コード・提出結果| L
    X -->|同じコードを PC 内で起動| K
```

家のマシンで動くのは、次の2つのタスクです。どちらも OS のスケジューラ（Windows はタスクスケジューラ、Linux は systemd）から起動するので、再起動してもログオンしなくても動きます。

| タスク | 動き方 | 役目 |
|---|---|---|
| `KITPortalNotifier` | 毎朝9時（最大5分ずらす）に起動して、数十秒で終了 | 課題を確認して LINE に通知 |
| `KITPortalMCP` | 起動時から常駐。落ちたら自動で再起動 | claude.ai・Duet からの問い合わせに答える |

ポータルのパスワードは、家のマシンの `.env` にだけ書きます。Claude・Google・LINE には渡りません。

## 中のしくみ

### ポータルの読み方

ポータルには API がないので、[Playwright](https://playwright.dev/python/) で画面のない Chromium を動かし、人と同じ手順で操作します。クリックや入力の順番はコードに固定で書いてあり、AI が画面を見て操作しているわけではありません。

1. 毎回まっさらなブラウザ環境（シークレットウィンドウ相当）を作り、画像・フォント・動画は読み込まない。
2. 学籍番号とパスワードを入れてログインする。ボタンが遅れて有効になる画面なので、ログインの送信が実際に出たかを確かめ、出ていなければ押し直す。
3. 課題状況照会を開いて表を「全件表示」にし、HTML を [BeautifulSoup](https://www.crummy.com/software/BeautifulSoup/) で「科目・課題名・受付開始・締切・提出状況」に分解する。
4. ログアウトしてブラウザを閉じる。Cookie もここで消える。

失敗したときは、その時の画面を `data/debug/` に残します（パスワード欄は空にしてから保存）。ポータルの画面が変わって要素が見つからないときは、「画面が想定と違う」エラーとして LINE で知らせます。

### LINE 通知

課題状況照会だけを読み、明日が締切で未提出の課題を1通にまとめて、LINE Messaging API で送ります。`data/state.json` に送った記録を残すので、同じ課題を同じ日に二度送りません。パスワード違いでログインに失敗したら、アカウントロックを避けるため自動実行を止めます。

PD の個人課題のように、ポータル上の締切が学期末になっている毎週の課題は、受付開始から7日後を「締切の目安」として扱います（[後述](#毎週の課題pd-の個人課題など)）。

### MCP サーバー

[FastMCP](https://gofastmcp.com/) で作っています。入り口は2つあります。

- **claude.ai・Duet**：`127.0.0.1:8787` だけで待ち受け、Tailscale Funnel が `https://〈マシン名〉.ts.net/mcp` へのアクセスを中継します。ルーターのポートは開けません。
- **Claude デスクトップ**：同じ PC の中で直接つなぐ stdio 方式です。

1回のログインでトップページと課題表をまとめて取り、10分間キャッシュします。同時に2つログインしないよう、処理は順番待ちにしています（eシラバスは複数タブでの同時操作ができないため）。

### 本人確認（リモート）

コネクタにつなぐときは Google ログインが必須です。Google に求める権限は `openid` と `userinfo.email`（メールアドレスを知ること）だけで、Gmail や Drive には触れません。

- ログインできても、`.env` の `ALLOWED_EMAILS` にないアドレスは何もできません。
- OAuth の戻り先は `claude.ai` と `claude.com` だけ受け付けます。
- ツールが呼ばれるたびに、誰が何を呼んだかを `data/mcp-http.log` に記録します。

### 提出

| ファイルの出どころ | 提出のされ方 |
|---|---|
| 自分で「提出ボックス」に入れたファイル | 確認コードなしで提出し、結果を LINE で知らせる |
| Claude が書いた文章 | LINE に届く6桁のコードを自分で Claude に伝えたときだけ提出する |

提出前に、課題名の一致・レポート課題か・未提出か・受付期間内か・ファイルの種類と大きさを確かめます。ポータルでは「レポート登録 → ファイル添付 → 登録確認 → 登録」と進め、最後に課題表を読み直して「提出済」になったかを確認します。詳しくは[課題の提出](#課題の提出claudeduet-から)を参照してください。

## フォルダ構成

```
kit-portal-notifier/
├── kitportal/
│   ├── __main__.py      # コマンド（run・test-line・dump・mcp-url・submit-dry-run など）
│   ├── config.py        # .env の読み込み
│   ├── portal.py        # Playwright でのログイン・画面操作
│   ├── parsers.py       # HTML から課題・メッセージ・予定を取り出す
│   ├── notifier.py      # 通知文を作って LINE に送る（毎朝の本体）
│   ├── state.py         # 送った記録（data/state.json）
│   ├── line.py          # LINE Messaging API
│   ├── remote_auth.py   # Google ログインと許可リスト、呼び出しの記録
│   ├── submission.py    # 提出ボックス・確認コード・回数制限・記録
│   └── submitter.py     # 提出の手順（確認 → 添付 → 登録 → 提出済の確認）
├── mcp_server.py        # MCP サーバー（stdio / HTTP）
├── deploy/              # Windows・Linux へのインストールと自動起動の登録
├── tests/               # 解析・通知・提出ルールのテスト（保存した HTML を使用）
├── .env.example         # 設定の見本（コピーして .env を作る）
├── requirements.txt     # 通知に必要なライブラリ
└── requirements-mcp.txt # MCP サーバーに必要なライブラリ
```

`.env`（パスワード）と `data/`（取得した内容・ログ）は `.gitignore` で除外しています。

## 必要なもの

- Python 3.10 以上
- LINE 公式アカウント（無料プラン）と Messaging API
- claude.ai・Duet から使う場合：[Tailscale](https://tailscale.com/)（個人利用は無料）と、Google Cloud の OAuth クライアント

---

## 何を知らせるか

`.env` の `NOTIFY_MODE` で、2通りから選べます。

### `NOTIFY_MODE=tomorrow`（既定）：明日締切の課題だけ

毎朝9時ごろ、KITナビ「課題状況照会」を見ます。**翌日が締切で未提出**の課題があれば、次のような1通を送ります。

```
📝 明日 12/08(火) が締切の課題（未提出 2件）
・23:59まで｜組込みシステム
　w09
・23:59まで｜オペレーティングシステム
　宿題w09
```

- 該当する課題がない日は送りません。
- 提出済みの課題は送りません。
- 同じ日に何度実行しても、同じ課題は1回だけです。
- 新着メッセージなど、課題以外の通知は送りません。
- 9時にマシンの電源が切れていた場合は、起動したあとに1回だけ実行します。

#### 毎週の課題（PD の個人課題など）

PD の個人課題（「課題2：10w-1試作検証活動まとめ６」など）は、ポータル上の締切がどれも学期末になっています。
そのままでは「明日締切」に引っかからないので、**受付開始から `WEEKLY_DUE_DAYS` 日後（既定7日）を締切の目安**にして、次の3回知らせます。

```
🆕 毎週の課題が出ました（1件）
・プロジェクトデザイン実践（実験）
　課題2：11w-1試作検証活動まとめ７（目安 12/25(金) 08:00）
```

- 出てすぐ（受付開始から2日以内の朝）に「出ました」
- 目安の前日の朝に「明日が締切（目安）」
- 目安を過ぎても未提出なら、1回だけ「目安を過ぎてまだ未提出」

対象は、科目名に `WEEKLY_COURSES`（既定 `プロジェクトデザイン`）を含み、受付期間が3週間以上あるレポート課題です。チーム課題は対象外です。
MCP の `get_assignments` も、この課題には `target_due`（目安の締切）を付け、「今週の課題」はこの目安で数えます。

### `NOTIFY_MODE=full`：全部入り（1日2回向け）

この場合は、自動実行を1日2回（7:30・19:30）にします。Linux は `deploy/kitportal.timer` のコメント参照、Windows は `register_task_windows.ps1 -Full` で登録します。

| 種類 | 取得元 | 通知のタイミング |
|---|---|---|
| 📝 締切が近い**未提出**の課題 | KITナビ「課題状況照会」 | 3日前・前日・当日の朝。当日の夜（17時以降）にまだ未提出ならもう一度 |
| 🔓 今日から提出できる課題 | 同上 | 提出開始日の朝（例: PD実践の毎週の課題） |
| 🆕 新しく出た課題 | 同上 | 一覧に初めて出たとき |
| 📌 連絡に書かれた締切・小テスト | トップの本人宛てメッセージの**件名** | 3日前・前日・当日 |
| 📩 新着メッセージ | トップの本人宛てメッセージ | 届いたあとの最初の実行 |
| 📅 今日の予定 | トップの「1週間の予定」 | 朝の実行 |

どちらのモードでも、ログインに失敗したときや画面が読めなかったときは、LINE で知らせます（1日1回まで）。

---

## 家のマシンへの入れ方（最短手順）

### 0. フォルダを置く

このフォルダ（`kit-portal-notifier`）を、家のマシンのホームフォルダに置きます。USB メモリ、`scp`、共有フォルダなど、方法は何でも構いません。

- Linux / Raspberry Pi：`~/kit-portal-notifier`
- Windows：`C:\kit-portal-notifier` など（パスに空白がない場所）

学内 Wi-Fi（KIT-WLAP2）ではライブラリのダウンロードがブロックされます。インストールは家の回線で行ってください。

### Linux / Raspberry Pi の場合

Python 3.10 以上が必要です。Raspberry Pi は 64bit 版の OS にしてください。

```bash
cd ~/kit-portal-notifier
bash deploy/install_linux.sh            # 1. 環境づくり（途中で sudo のパスワードを聞かれることがあります）
nano .env                               # 2. 学籍番号・パスワード・LINE の2項目を書く
bash deploy/install_linux.sh --enable   # 3. ログイン確認 → LINE テスト → 自動実行を有効化
```

`install_linux.sh` がやること：

- 仮想環境を作ってライブラリを入れる
- Chromium を入れる（Playwright 版が入らなければ OS の chromium を使う）
- `.env` を自分だけ読める権限にする
- 自己テストを実行する
- systemd のタイマーを配置する

`--enable` は、実際にログインして通知文が作れることと、LINE に届くことを確かめてから、タイマーを有効にします。マシンのタイムゾーンが日本時間でないと警告が出るので、`sudo timedatectl set-timezone Asia/Tokyo` で直してください。

### Windows の場合

Python 3.10 以上（python.org 版）が必要です。PowerShell をこのフォルダで開いて、次を実行します。

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\install_windows.ps1            # 1. 環境づくり
notepad .env                            # 2. 学籍番号・パスワード・LINE の2項目を書く
.\deploy\install_windows.ps1 -Check     # 3. ログイン確認 → LINE テスト
```

最後に、**管理者として開いた PowerShell** で次を実行すると、自動実行が始まります。ログオンしていなくても動きます。

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\register_task_windows.ps1
```

スリープすると実行されません。電源設定でスリープしないようにしてください。

---

## LINE の準備

1. [LINE Official Account Manager](https://manager.line.biz/) で LINE公式アカウントを作ります（無料のコミュニケーションプランで OK）。
2. そのアカウントの「設定」→「Messaging API」で **Messaging API を有効化**します。
3. [LINE Developers コンソール](https://developers.line.biz/console/) でそのチャネルを開き、次の2つを `.env` に書きます。
   - 「Messaging API設定」タブ → **チャネルアクセストークン（長期）** を発行 → `LINE_CHANNEL_ACCESS_TOKEN`
   - 「チャネル基本設定」タブ → **あなたのユーザーID**（`U` で始まる文字列）→ `LINE_USER_ID`
4. 「Messaging API設定」タブの QR コードを読み取り、自分の LINE で**友だち追加**します。
5. 自動応答が邪魔なら、Official Account Manager の「応答設定」で応答メッセージをオフにします。

無料プランで送れるのは月200通までです。このツールは1回の実行で最大1通です。`tomorrow` なら多くても月31通、`full` でも月62通です。

## .env の項目

| 項目 | 内容 |
|---|---|
| `KIT_ID` / `KIT_PASSWORD` | 学生ポータルの学籍番号とパスワード |
| `LINE_CHANNEL_ACCESS_TOKEN` / `LINE_USER_ID` | 上の LINE の準備で控えたもの |
| `NOTIFY_MODE` | `tomorrow`（既定・明日締切の課題だけ）か `full`（全部入り） |
| `REMIND_DAYS` | `full` のとき、何日前に知らせるか。既定 `3,1,0` |
| `MUTE_SENDERS` | `full` のとき、連絡の締切・新着を知らせない差出人（例: `進路開発センター`）。課題の通知には影響しません |
| `WEEKLY_COURSES` | 締切の目安で扱う毎週の課題の科目名（カンマ区切り）。既定 `プロジェクトデザイン` |
| `WEEKLY_DUE_DAYS` | 受付開始から何日後を目安にするか。既定 `7`、`0` で無効 |
| `CHROMIUM_PATH` | OS の Chromium を使うときだけ（インストーラーが自動で書きます） |
| `CACHE_MINUTES` | MCP サーバーがポータルを読み直す間隔（既定10分） |

`.env` にはパスワードが入ります。人に渡したり、GitHub に上げたりしないでください（`.gitignore` で除外済み）。

## 常時起動マシン向けの工夫

- **常駐しない**：1回あたり数十秒で終わり、その間だけ Chromium が動きます。
- **必要な画面だけ見てすぐログアウト**：`tomorrow` では課題状況照会だけを開きます（`full` ではトップも）。
- **画像・フォントを読み込まない**：通信量と CPU を節約します。
- **ログインに失敗したら自動実行を止める**：パスワード変更などで失敗し続けると、アカウントがロックされる恐れがあるためです。止めたことは LINE で1回だけ知らせ、`.env` を直すと自動で再開します。
- **電源が落ちていた分は、起動後に1回だけ実行**します。
- 優先度を下げて実行し、他の処理の邪魔をしません。

## 手動で使うコマンド

```bash
.venv/bin/python -m kitportal run --dry-run   # 通知文を画面に出すだけ（送信・記録しない）
.venv/bin/python -m kitportal run             # 本番と同じ動き
.venv/bin/python -m kitportal test-line       # LINE にテスト送信
.venv/bin/python -m kitportal dump            # トップと課題状況照会の画面を data/debug に保存
.venv/bin/python -m kitportal parse-file F    # 保存した HTML を解析（ログイン不要）
.venv/bin/python -m kitportal unblock         # ログイン失敗による停止を解除
```

Windows では `.venv/bin/python` を `.venv\Scripts\python` に読み替えてください。

## Claude から使う（MCP サーバー）

Claude デスクトップアプリを使う PC（ThinkPad など）にも、このフォルダを置きます。

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements-mcp.txt
.venv\Scripts\python -m playwright install chromium
copy .env.example .env      # 学籍番号とパスワードだけ書けば OK（LINE は不要）
```

`%APPDATA%\Claude\claude_desktop_config.json` に次を追加して、Claude を再起動します（パスは置いた場所に合わせる）。

```json
{
  "mcpServers": {
    "kit-portal": {
      "command": "C:\\kit-portal-notifier\\.venv\\Scripts\\python.exe",
      "args": ["C:\\kit-portal-notifier\\mcp_server.py"]
    }
  }
}
```

| ツール | 内容 |
|---|---|
| `get_assignments` | 課題状況照会の課題（未提出だけ・○日以内・キーワードで絞り込み可） |
| `get_messages` | 本人宛てメッセージ（未読だけ・キーワードで絞り込み可） |
| `get_deadlines` | 連絡の件名から拾った締切・小テスト |
| `get_week_schedule` | 1週間の予定 |
| `get_common_notices` | 共通告知 |
| `get_assignment_detail` | 課題の説明文（「PDFファイルを提出すること．」など）を読む |
| `list_submission_files` | 提出ボックスに入っているファイル（※） |
| `submit_inbox_file` | 提出ボックスのファイルをレポート課題に提出（※・下見モードあり） |
| `prepare_text_submission` | Claude が書いた文章の提出を準備し、LINE に確認コードを送る（※） |
| `confirm_submission` | 確認コードで、準備した提出を実行（※） |

※ は `.env` で `SUBMIT_ENABLED=1` にしたときだけ使えます（後述「課題の提出」）。ほかはすべて読み取り専用です。ポータルへのログインは `CACHE_MINUTES`（既定10分）に1回までにまとめています。

## claude.ai・Claude Duet から使う（リモート MCP）

claude.ai や Claude Duet は Anthropic のクラウドから MCP サーバーにつなぎに来ます。そのため、家の常時起動マシンで MCP サーバーを HTTP で動かし、**Tailscale Funnel** で HTTPS の URL を付けて公開します。

```
claude.ai / Duet ──HTTPS──▶ https://<家のマシン>.<tailnet>.ts.net/<秘密の文字列>/mcp
                                  │ Tailscale Funnel
                                  ▼
                     家のマシン 127.0.0.1:8787（mcp_server.py --http）
```

### 1. MCP サーバーを常駐させる（家の Windows）

管理者として開いた PowerShell で、プロジェクトのフォルダから次を実行します。

```powershell
Get-ChildItem -Recurse | Unblock-File
Set-ExecutionPolicy -Scope Process Bypass -Force
.\deploy\register_mcp_http_windows.ps1
```

このスクリプトは次のことをします。

- MCP 用のライブラリ（fastmcp）が入っていなければ入れる
- 秘密の URL 方式なら、URL に入れる秘密の文字列を `.env` の `MCP_URL_SECRET` に作る
- Windows 起動時に `mcp_server.py --http` が動くよう、タスク「KITPortalMCP」を登録する（止まったら1分後に再起動）
- その場で起動して、応答があるか確かめる

Linux の場合は `deploy/kitportal-mcp.service` を `~/.config/systemd/user/` に置き、`python -m kitportal new-secret` を実行してから `systemctl --user enable --now kitportal-mcp.service` を実行します。

### 2. Tailscale Funnel で公開する

1. 家のマシンに [Tailscale](https://tailscale.com/download) を入れて、サインインします（個人利用は無料）。
2. **管理者のコマンドプロンプト**で次を実行します。

   ```
   tailscale funnel --bg 8787
   ```

   初回は、HTTPS や Funnel を有効にするためのリンクが表示されます。リンクを開いて許可してから、もう一度同じコマンドを実行してください。`Available on the internet: https://….ts.net` と出れば公開できています。`--bg` を付けると、ウィンドウを閉じても公開が続きます。再起動したあとは `tailscale funnel status` で、公開が続いているか確認してください。
3. 登録する URL を表示します。

   ```powershell
   .venv\Scripts\python -m kitportal mcp-url
   ```

### 3. claude.ai にカスタムコネクタとして追加する

1. claude.ai の「設定」→「コネクタ」→「カスタムコネクタを追加」を開きます。
2. 名前（例: `KITポータル`）と、上の URL を入れます。OAuth の欄は空のままで構いません。
3. 「追加」を押します。

カスタムコネクタはアカウントに登録されるので、Claude Duet からも同じものが使えます。

### 安全のための注意（秘密の URL 方式）

- **この URL がパスワード代わり**です。URL を知っている人は誰でも、課題やメッセージを読めてしまいます。人に見せたり、スクリーンショットに写したりしないでください。
- 漏れたかもしれないときは、`python -m kitportal new-secret --force` で作り直します。そのあと、タスク「KITPortalMCP」を再起動し、コネクタの URL も新しいものに変えてください。
- MCP サーバーは 127.0.0.1 だけで待ち受けます。秘密のパス以外への要求には 404 を返します。
- この方式では、提出用のツールは使えません（読み取りだけ）。
- 動きは `data\mcp-http.log` に記録されます。

## Google ログインの準備（おすすめ・提出を使うなら必須）

コネクタを使うたびに Google アカウントでのログインが必要になります。ログインできても、`.env` の `ALLOWED_EMAILS` に書いたアドレス以外は何もできません。

### 1. Google Cloud で OAuth クライアントを作る

1. [Google Cloud コンソール](https://console.cloud.google.com/) で新しいプロジェクトを作ります（名前は例えば `kit-portal-mcp`）。
2. 「Google Auth Platform」（OAuth 同意画面）を開き、始めます。
   - アプリ名とサポートメールに、自分の名前と Gmail を入れます。
   - 対象は「外部」を選びます。
   - 連絡先にも自分の Gmail を入れます。
3. 「データアクセス」で、スコープに `openid` と `.../auth/userinfo.email` だけを追加します。それ以外は追加しないでください。
4. 「対象」の「テストユーザー」に、自分の Gmail を追加します。公開ステータスは「テスト中」のままで構いません。この2つのスコープだけなら、7日ごとにログインが切れることはありません。
5. 「クライアント」→「クライアントを作成」で、種類を「ウェブ アプリケーション」にします。「承認済みのリダイレクト URI」には、次を入れます。
   ```
   https://<家のマシン>.<tailnet>.ts.net/auth/callback
   ```
   正確な値は `.venv\Scripts\python -m kitportal mcp-url` で表示されます（先に `.env` に `MCP_AUTH=google` を書いておく）。
6. 作成後に表示される「クライアント ID」と「クライアント シークレット」を控えます。

### 2. .env に書く

```
MCP_AUTH=google
GOOGLE_CLIENT_ID=xxxxxxxx.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-xxxxxxxx
ALLOWED_EMAILS=あなたの@gmail.com
```

`MCP_PUBLIC_URL` は空のままで大丈夫です（Tailscale の名前から自動で決まります）。

### 3. 再起動してコネクタをつなぎ直す

1. 管理者の PowerShell で `.\deploy\register_mcp_http_windows.ps1` を、もう一度実行します（MCP サーバーが新しい設定で起動し直します）。
2. claude.ai の「設定」→「コネクタ」で、今の（秘密の URL の）コネクタを削除します。
3. 「カスタムコネクタを追加」で、`https://<家のマシン>.<tailnet>.ts.net/mcp` を登録します。
4. 「連携」を押すと、確認画面と Google のログイン画面が出るので、`ALLOWED_EMAILS` のアカウントでログインします。

Claude Duet も同じコネクタを使います。秘密の URL は使わなくなるので、`.env` の `MCP_URL_SECRET` は消してかまいません。

## 課題の提出（Claude・Duet から）

### しくみ

| ファイルの出どころ | 提出のされ方 |
|---|---|
| **あなたが「提出ボックス」に入れたファイル** | 例外として、確認コードなしで Claude がそのまま提出します。提出後すぐに LINE で知らせます |
| Claude が書いた文章（.txt・.md・ソースコードなど） | LINE に届く6桁の確認コードを、あなたが Claude に伝えたときだけ提出します（30分有効・5回間違えると取り消し） |

ツールは、次の場合には止まり、何も提出しません。

- **課題の取り違え**：課題の key と課題名の両方が一致しないとき。
- **対象外の課題**：「レポート課題」以外（PD のチーム課題、ポートフォリオなど）。
- **出せない状態**：提出済み、または提出期間外のとき。再提出はしません。
- **解答欄の形が合わない**：ファイル1つ以外の解答欄（文章入力など）があるとき。
- **ファイルの形式違い**：課題の説明に「PDF」とあるのに、PDF 以外を出そうとしたとき。
- **ファイルの問題**：提出ボックスの外のファイル、許可していない種類のファイル、空のファイル、20MB を超えるファイル、置いてから10秒経っていないファイル（同期の途中かもしれないため）。
- **回数の上限**：提出は1日10件まで、文章の準備は1時間に10件まで。

提出したファイルは、提出ボックスの中の「提出済み」フォルダに移ります。同じファイルが二重に出ることはありません。すべての操作は、`data\submissions.log` に記録されます。確認画面と完了画面のスクリーンショットは `data\debug\` に残ります。

### 設定

`.env` に次を書いて、`register_mcp_http_windows.ps1` を実行し直します。

```
SUBMIT_ENABLED=1
SUBMIT_INBOX=G:\マイドライブ\KIT提出ボックス
```

`SUBMIT_INBOX` は、家のマシンにある提出ボックスのフォルダです。家のマシンに「Google ドライブ パソコン版」を入れて、ドライブに `KIT提出ボックス` フォルダを作り、そのパスを書きます。こうすると、ThinkPad やスマホからドライブにファイルを入れるだけで届きます。空にすると、`data\submit_inbox` になります。

提出用のツールが使えるのは、Google ログイン方式のコネクタと、PC 内のローカル版（stdio）だけです。

### 下見だけする

家のマシンで次を実行すると、登録確認の画面まで進めて止まります。何も提出されません。ポータルの画面が変わっていないかを確かめたいときに使います。

```powershell
.venv\Scripts\python -m kitportal submit-dry-run --title 宿題w10 --file C:\どこか\テスト.pdf
```

「確認画面のボタン」に `登録` が出ていれば、そのまま提出できる状態です。

### 使い方の例

- 「提出ボックスの `宿題w09.pdf` を、オペレーティングシステムの宿題w09 に出して」
- 「まず下見だけして」と言うと、確認画面まで進めて止めます（`dry_run`）。
- 「このコードをレポート6 に main.c として出して」と言うと、LINE に確認コードが届きます。コードを Claude に伝えると提出されます。

## 困ったとき

| 症状 | 確認すること |
|---|---|
| 通知が来ない | `data/kitportal.log` を見る。`run --dry-run` で通知文が出るか確認 |
| 「ログインできませんでした」が届いた | `.env` のパスワードを直す（保存すると次回から再開）。直したのに止まったままなら `unblock` |
| 「画面が読み取れませんでした」「課題一覧が読めませんでした」が届いた | ポータルの仕様変更の可能性があります。`data/debug/` の HTML とスクリーンショットを確認 |
| Linux で時刻がずれる | `timedatectl` でタイムゾーンが Asia/Tokyo か確認 |

`data/` フォルダには取得した内容やログが入ります。個人情報を含むので、人に渡すときは注意してください。

## 注意

- 大学の情報システム利用規程を確認したうえで、自分のアカウントだけで使ってください。
- アクセスは自動実行（既定は1日1回）と、Claude から聞いたとき（10分に1回まで）に抑えています。間隔を極端に短くしないでください。

## テスト

ポータルにはつながず、`tests/fixtures/` に保存した HTML（個人情報は架空のものに置き換え済み）で解析・通知・提出ルールを確かめます。

```bash
.venv/bin/python tests/test_parsers.py      # pytest があれば python -m pytest -q tests でも可
```
