"""ポータル（eシラバス）へのレポート提出の本体。

  ログイン → 課題状況照会 → 科目の eシラバス → 「レポート提出」→「レポート登録」
  → ファイル添付 →「登録確認」→（下見ならここで終了）→ 最後のボタン → 課題状況照会で「提出済」を確認

安全のための確認はすべてここで行う（呼び出し側の言い分は信用しない）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

from .config import Settings
from .line import LineError, push_text
from .parsers import Assignment, LayoutChanged, parse_assignments, parse_report_entry, parse_report_summary
from .portal import portal_session, same_title_key
from .submission import SubmissionError, audit, check_rate, file_sha256, validate_file

log = logging.getLogger(__name__)


def notify(settings: Settings, text: str) -> bool:
    """LINE に送る。送れたら True。"""
    if not settings.line_enabled:
        return False
    try:
        push_text(settings.line_token, settings.line_user_id, text)
        return True
    except LineError:
        log.exception("LINE 送信に失敗")
        return False


def find_assignment(assignments: list[Assignment], key: str) -> Assignment:
    for a in assignments:
        if a.key == key:
            return a
    raise SubmissionError("その課題が課題状況照会に見つかりません。get_assignments で最新の key を確認してください。")


def check_submittable(a: Assignment, now: datetime, expected_title: str | None = None) -> None:
    if expected_title is not None and expected_title.strip() != a.title:
        raise SubmissionError(f"課題名が一致しません（指定:「{expected_title}」／実際:「{a.title}」）。取り違え防止のため止めました。")
    if not a.is_report:
        raise SubmissionError(f"「{a.kind}」はツールでは提出できません（レポート課題だけ対応）。ポータルから提出してください。")
    if not a.risyu_code or not a.open_year:
        raise SubmissionError("この課題の科目情報が読み取れませんでした。ポータルから提出してください。")
    if a.submitted:
        raise SubmissionError("この課題はもう提出済みです（再提出はツールでは行いません）。")
    if not a.is_open(now):
        raise SubmissionError("いまは提出期間外です。")


def _text(html: str) -> str:
    return BeautifulSoup(html, "html.parser").get_text("\n", strip=True)


def read_assignment_detail(settings: Settings, key: str) -> dict:
    """課題の説明文と解答欄の種類を読む（何も送らない）。"""
    with portal_session(settings) as s:
        a = find_assignment(parse_assignments(s.assignments_html()), key)
        if not a.is_report or not a.risyu_code:
            return {"assignment": a.to_dict(), "description": None, "note": "レポート課題以外は説明を読めません"}
        s.open_course(a.open_year, a.risyu_code)
        summary = parse_report_summary(s.open_report_dialog(a.title))
        if a.submitted:
            return {"assignment": a.to_dict(), "summary": summary, "description": None, "note": "提出済み"}
        entry = parse_report_entry(s.open_report_entry())
    return {
        "assignment": a.to_dict(),
        "summary": summary,
        "description": entry.description,
        "answer": "ファイル1つ" if (len(entry.file_questions) == 1 and not entry.other_questions)
        else f"ファイル欄{len(entry.file_questions)}・その他の欄{len(entry.other_questions)}（ツールでは提出不可）",
        "pdf_required": "PDF" in entry.description.upper(),
    }


def submit_report(
    settings: Settings,
    *,
    key: str,
    file_path: Path,
    expected_title: str | None,
    dry_run: bool,
    origin: str,
) -> dict:
    """レポートを提出する。dry_run=True なら「登録確認」の画面で止める（何も提出しない）。"""
    now = datetime.now()
    validate_file(file_path)
    sha = file_sha256(file_path)
    if not dry_run:
        check_rate(settings, "submitted")

    debug_dir = settings.data_dir / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")

    with portal_session(settings) as s:
        a = find_assignment(parse_assignments(s.assignments_html()), key)
        check_submittable(a, now, expected_title)

        s.open_course(a.open_year, a.risyu_code)
        summary = parse_report_summary(s.open_report_dialog(a.title))
        if summary["title"] and same_title_key(summary["title"]) != same_title_key(a.title):
            raise LayoutChanged(f"開いた画面の課題名が違います（{summary['title']}）")
        if "未提出" not in summary["status"]:
            raise SubmissionError(f"提出画面の状態が「{summary['status']}」なので止めました。")

        entry = parse_report_entry(s.open_report_entry())
        if entry.other_questions or len(entry.file_questions) != 1:
            raise SubmissionError("この課題はファイル1つ以外の解答欄があるので、ツールでは提出できません。ポータルから提出してください。")
        if "PDF" in entry.description.upper() and file_path.suffix.lower() != ".pdf":
            raise SubmissionError(f"課題の説明に「PDF」とあるので、{file_path.suffix} のファイルは出しません。")

        confirm_html = s.attach_and_confirm(file_path)
        confirm_text = _text(confirm_html)
        buttons = s.final_button_names()
        s.screenshot(debug_dir / f"submit-confirm-{stamp}.png")

        base = {
            "course": a.course_short, "title": a.title, "end": a.end.isoformat(timespec="minutes") if a.end else None,
            "file_name": file_path.name, "size_kb": round(file_path.stat().st_size / 1024, 1),
            "sha256": sha[:12], "description": entry.description,
        }
        if dry_run:
            audit(settings, "dry_run", origin=origin, **base)
            return {**base, "dry_run": True, "submitted": False, "confirm_page_buttons": buttons,
                    "confirm_page_text": confirm_text[:1500],
                    "note": "下見のため、最後のボタンは押していません。"}

        audit(settings, "submitting", origin=origin, **base)
        s.press_final()
        s.screenshot(debug_dir / f"submit-done-{stamp}.png")

        # 課題状況照会で「提出済」になったかを確かめる
        after = find_assignment(parse_assignments(s.assignments_html()), key)

    ok = after.submitted
    audit(settings, "submitted" if ok else "submit_unconfirmed", origin=origin, status=after.status, **base)
    if not ok:
        notify(settings, f"⚠️ 提出したはずですが、課題状況照会がまだ「{after.status}」です。\n{a.course_short}｜{a.title}\nポータルで確認してください。")
    return {**base, "dry_run": False, "submitted": ok, "status_after": after.status}
