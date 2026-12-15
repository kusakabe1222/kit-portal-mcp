"""コマンドライン入口。

  python -m kitportal run            ポータルを確認して LINE に通知（定期実行用）
  python -m kitportal run --dry-run  通知文を画面に出すだけ（送信・記録しない）
  python -m kitportal test-line      LINE にテスト送信
  python -m kitportal dump           トップと課題状況照会の画面を data/debug に保存（解析用）
  python -m kitportal parse-file F   保存した HTML ファイルを読んで結果を表示（ログイン不要）
  python -m kitportal unblock        ログイン失敗による停止を解除
  python -m kitportal new-secret     リモート MCP 用の秘密の文字列を .env に作る
  python -m kitportal mcp-url        カスタムコネクタに登録する URL を表示
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime
from logging.handlers import RotatingFileHandler

from .config import ConfigError, load_settings


def _setup_logging(data_dir, verbose: bool) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = RotatingFileHandler(data_dir / "kitportal.log", maxBytes=512_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)


def cmd_parse_file(path: str) -> int:
    from .parsers import extract_deadlines, format_date, parse_assignments, parse_messages, parse_week_schedule

    html = open(path, encoding="utf-8", errors="replace").read()
    today = date.today()

    if 'id="DTDashboardMyList"' in html:  # 課題状況照会の画面
        items = parse_assignments(html)
        pending = [a for a in items if not a.submitted]
        print(f"課題 {len(items)}件（未提出 {len(pending)}件）")
        for a in sorted(items, key=lambda x: (x.end or datetime.max)):
            end = f"{format_date(a.end.date())} {a.end:%H:%M}" if a.end else "—"
            print(f"  {end} [{a.status}] {a.course_short}｜{a.title[:40]}")
        print("※ 保存した画面がページ送り中なら、表示中の分だけです")
        return 0

    msgs = parse_messages(html, today)
    print(f"メッセージ {len(msgs)}件（未読 {sum(m.unread for m in msgs)}件）")
    for m in msgs[:10]:
        print(f"  {format_date(m.date)} {'●' if m.unread else ' '} {m.title[:40]}（{m.sender}）")
    print("締切・小テスト:")
    for d in sorted(extract_deadlines(msgs), key=lambda x: x.due):
        print(f"  {format_date(d.due)} [{d.kind}] {d.title[:40]}（{d.sender}）")
    print("今週の予定:")
    for s in parse_week_schedule(html, today):
        print(f"  {format_date(s.date)} {s.text}")
    return 0


_SECRET_RE = r"(?m)^MCP_URL_SECRET=(.*)$"


def cmd_new_secret(force: bool) -> int:
    """リモート MCP の URL に入れる秘密の文字列を作って .env に書く。"""
    import re
    import secrets

    from .config import ENV_FILE

    if not ENV_FILE.exists():
        print(f"{ENV_FILE} がありません。先に .env を作ってください。", file=sys.stderr)
        return 1
    text = ENV_FILE.read_text(encoding="utf-8-sig")
    m = re.search(_SECRET_RE, text)
    if m and len(m.group(1).strip()) >= 24 and not force:
        print("MCP_URL_SECRET はもう設定されています。")
        print("作り直すと今の URL は使えなくなります。作り直すなら: python -m kitportal new-secret --force")
        return cmd_mcp_url()
    secret = secrets.token_urlsafe(32)
    line = f"MCP_URL_SECRET={secret}"
    if m:
        text = text[: m.start()] + line + text[m.end():]
    else:
        text = (
            text.rstrip("\n")
            + "\n\n# リモート MCP の URL に入れる秘密の文字列。URL を知っている人は誰でも使えるので、人に見せないこと\n"
            + line + "\n"
        )
    ENV_FILE.write_text(text, encoding="utf-8")
    print("MCP_URL_SECRET を .env に書きました。")
    print("HTTP の MCP サーバーを動かしている場合は、再起動すると新しい URL になります。")
    return cmd_mcp_url()


def _tailscale_host() -> str | None:
    import json
    import shutil
    import subprocess
    from pathlib import Path

    exe = shutil.which("tailscale")
    if exe is None:
        win = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        exe = str(win) if win.exists() else None
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=15)
        return json.loads(out.stdout.decode("utf-8", "replace"))["Self"]["DNSName"].rstrip(".") or None
    except Exception:  # noqa: BLE001
        return None


def cmd_mcp_url() -> int:
    """カスタムコネクタに登録する URL を表示する。"""
    import os

    from dotenv import load_dotenv

    from .config import ENV_FILE

    load_dotenv(ENV_FILE)
    google = (os.environ.get("MCP_AUTH") or ("google" if os.environ.get("GOOGLE_CLIENT_ID") else "secret")).lower() == "google"
    public = (os.environ.get("MCP_PUBLIC_URL") or "").strip().rstrip("/")
    host = None if public else _tailscale_host()
    base = public or (f"https://{host}" if host else "https://<家のマシン名>.<tailnet名>.ts.net")
    print()
    if google:
        print("カスタムコネクタに登録する URL（Google ログイン方式）:")
        print(f"  {base}/mcp")
        print("Google Cloud の「承認済みのリダイレクト URI」に登録するもの:")
        print(f"  {base}/auth/callback")
    else:
        secret = (os.environ.get("MCP_URL_SECRET") or "").strip()
        if len(secret) < 24:
            print("MCP_URL_SECRET がありません。先に: python -m kitportal new-secret", file=sys.stderr)
            return 1
        print("カスタムコネクタに登録する URL（人に見せないこと）:")
        print(f"  {base}/{secret}/mcp")
    if not public and not host:
        print("  ※ Tailscale の名前が取れなかったので、<…> の部分は `tailscale funnel status` の表示に置き換えてください")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows のタスクスケジューラ実行時などに絵文字で落ちないようにする
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="kitportal", description="KIT 学生ポータル通知ツール")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="ポータルを確認して通知")
    p_run.add_argument("--dry-run", action="store_true", help="送信も記録もせず通知文を表示")
    sub.add_parser("test-line", help="LINE にテスト送信")
    sub.add_parser("dump", help="画面を data/debug に保存")
    p_pf = sub.add_parser("parse-file", help="保存した HTML を解析（ログイン不要）")
    p_pf.add_argument("path")
    sub.add_parser("unblock", help="ログイン停止を解除")
    p_ns = sub.add_parser("new-secret", help="リモート MCP 用の秘密の文字列を .env に作る")
    p_ns.add_argument("--force", action="store_true", help="すでにあっても作り直す")
    sub.add_parser("mcp-url", help="カスタムコネクタに登録する URL を表示")
    p_sd = sub.add_parser("submit-dry-run", help="提出の下見（登録確認の画面まで進めて止める。何も提出しない）")
    p_sd.add_argument("--title", required=True, help="課題名（例: 宿題w10）")
    p_sd.add_argument("--file", required=True, help="添付するファイル")
    args = ap.parse_args(argv)

    if args.cmd == "parse-file":
        return cmd_parse_file(args.path)
    if args.cmd == "new-secret":
        return cmd_new_secret(args.force)
    if args.cmd == "mcp-url":
        return cmd_mcp_url()

    try:
        settings = load_settings(require_line=(args.cmd == "test-line"))
    except ConfigError as e:
        print(f"設定エラー: {e}", file=sys.stderr)
        return 1
    _setup_logging(settings.data_dir, args.verbose)

    if args.cmd == "run":
        from .notifier import run

        return run(settings, dry_run=args.dry_run)

    if args.cmd == "test-line":
        from .line import push_text

        push_text(settings.line_token, settings.line_user_id, "✅ KITポータル通知のテストです。届いていれば設定OK！")
        print("送信しました")
        return 0

    if args.cmd == "dump":
        from .portal import portal_session

        out = settings.data_dir / "debug"
        out.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        with portal_session(settings) as s:
            (out / f"top-{stamp}.html").write_text(s.top_html(), encoding="utf-8")
            s.screenshot(out / f"top-{stamp}.png")
            (out / f"assignments-{stamp}.html").write_text(s.assignments_html(), encoding="utf-8")
            s.screenshot(out / f"assignments-{stamp}.png")
        print(f"保存しました: {out}")
        return 0

    if args.cmd == "submit-dry-run":
        from pathlib import Path

        from .parsers import parse_assignments
        from .portal import portal_session
        from .submitter import submit_report

        from .parsers import LayoutChanged
        from .submission import SubmissionError

        with portal_session(settings) as s:
            cands = [a for a in parse_assignments(s.assignments_html()) if a.title == args.title]
        if len(cands) != 1:
            print(f"課題名「{args.title}」の課題が {len(cands)} 件見つかりました（1件のはず）", file=sys.stderr)
            return 1
        try:
            result = submit_report(settings, key=cands[0].key, file_path=Path(args.file),
                                   expected_title=args.title, dry_run=True, origin="cli")
        except (SubmissionError, LayoutChanged) as e:
            print(f"下見で止まりました（提出はしていません）: {e}", file=sys.stderr)
            return 1
        print(f"下見OK（提出はしていません）: {result['course']}｜{result['title']}")
        print(f"  課題の説明: {result['description']}")
        print(f"  確認画面のボタン: {result['confirm_page_buttons']}")
        print("  確認画面の内容:")
        for line in result["confirm_page_text"].splitlines()[:25]:
            print(f"    {line}")
        print(f"  スクリーンショット: {settings.data_dir / 'debug'}")
        return 0

    if args.cmd == "unblock":
        from .state import load_state, save_state

        path = settings.data_dir / "state.json"
        st = load_state(path)
        st.login_blocked_at = None
        save_state(path, st)
        print("ログイン停止を解除しました")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
