"""定期実行の本体：ポータルを確認して、知らせることがあれば LINE に1通送る。"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

from .config import ENV_FILE, Settings
from .line import LineError, push_text
from .parsers import (
    Assignment,
    Deadline,
    LayoutChanged,
    Message,
    ScheduleItem,
    extract_deadlines,
    format_date,
    parse_assignments,
    parse_messages,
    parse_week_schedule,
    weekly_due,
)
from .portal import LoginError, portal_session
from .state import State, load_state, save_state

log = logging.getLogger(__name__)

MAX_LIST = 10
EVENING_HOUR = 17  # これ以降の実行で、今日締切の未提出課題をもう一度知らせる


def _when(days_left: int) -> str:
    if days_left == 0:
        return "今日"
    if days_left == 1:
        return "明日"
    return f"あと{days_left}日"


def _short(s: str, n: int = 48) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _due_label(a: Assignment) -> str:
    if a.end is None:
        return "締切なし"
    return f"{format_date(a.end.date())} {a.end:%H:%M}"


def _assignment_updates(
    assignments: list[Assignment],
    state: State,
    settings: Settings,
    now: datetime,
) -> tuple[list[tuple[Assignment, str]], list[Assignment], list[Assignment], bool]:
    """(締切が近いもの, 今日から受付のもの, 新しく出たもの, 初回かどうか) を返し、state を更新する。"""
    today = now.date()
    first = not state.seen_assignments
    seen = set(state.seen_assignments)
    reminded = set(state.reminded)
    last_run_date = datetime.fromisoformat(state.last_run).date() if state.last_run else None

    def mark(key: str) -> None:
        if key not in reminded:
            reminded.add(key)
            state.reminded.append(key)

    due: list[tuple[Assignment, str]] = []
    opened: list[Assignment] = []
    new: list[Assignment] = []

    for a in sorted(assignments, key=lambda x: (x.end or datetime.max, x.course, x.title)):
        is_new = a.key not in seen
        if is_new:
            seen.add(a.key)
            state.seen_assignments.append(a.key)
        if a.submitted:
            continue

        listed = False
        left = a.days_left(today)
        if left is not None and left >= 0:
            if left == 0 and now.hour >= EVENING_HOUR:
                # 締切当日の夜：まだ出していなければもう一度
                if a.end > now and f"a:{a.key}:eve" not in reminded:
                    due.append((a, "今夜"))
                    listed = True
                mark(f"a:{a.key}:eve")
                for t in settings.remind_days:
                    mark(f"a:{a.key}:{t}")
            else:
                hits = [t for t in settings.remind_days if left <= t]
                if hits and f"a:{a.key}:{min(hits)}" not in reminded:
                    due.append((a, _when(left)))
                    listed = True
                for t in hits:
                    mark(f"a:{a.key}:{t}")

        # 受付がまだ先の課題は「今日から提出できる」の通知を残しておく
        already_open = a.start is None or a.start.date() <= today
        if listed or first:
            if already_open:
                mark(f"a:{a.key}:open")
            continue
        if is_new:
            new.append(a)
            if already_open:
                mark(f"a:{a.key}:open")
        elif (
            a.start is not None
            and last_run_date is not None
            and last_run_date < a.start.date() <= today
            and f"a:{a.key}:open" not in reminded
        ):
            opened.append(a)
            mark(f"a:{a.key}:open")

    return due, opened, new, first


def build_report(
    messages: list[Message],
    schedule: list[ScheduleItem],
    state: State,
    settings: Settings,
    now: datetime,
    assignments: list[Assignment] | None = None,
) -> str | None:
    """state を更新しつつ、送るべき通知文を作る。送るものがなければ None。"""
    today = now.date()
    first_run = state.first_run
    seen = set(state.seen_messages)
    muted = lambda m: any(x in m.sender for x in settings.mute_senders)  # noqa: E731

    # ---- 課題状況照会
    a_due: list[tuple[Assignment, str]] = []
    a_open: list[Assignment] = []
    a_new: list[Assignment] = []
    a_first = False
    if assignments is not None:
        a_due, a_open, a_new, a_first = _assignment_updates(assignments, state, settings, now)

    # ---- 新着メッセージ
    new_msgs = [m for m in messages if m.key not in seen]
    for m in new_msgs:
        state.seen_messages.append(m.key)
    new_to_show = [] if first_run else [m for m in new_msgs if not muted(m)]

    # ---- 連絡の件名から拾った締切（一覧から消えても覚えておく）
    for d in extract_deadlines(messages, settings.mute_senders):
        state.deadlines.setdefault(d.key, d.to_dict())
    deadlines = [Deadline.from_dict(v) for v in state.deadlines.values()]
    state.deadlines = {d.key: d.to_dict() for d in deadlines if d.days_left(today) >= -1}

    reminded = set(state.reminded)
    due_soon: list[Deadline] = []
    for d in sorted(deadlines, key=lambda x: (x.due, x.title)):
        left = d.days_left(today)
        if left < 0:
            continue
        hits = [t for t in settings.remind_days if left <= t]
        if not hits:
            continue
        if f"{d.key}:{min(hits)}" in reminded:
            continue
        due_soon.append(d)
        for t in hits:
            state.reminded.append(f"{d.key}:{t}")

    todays = [s for s in schedule if s.date == today] if now.hour < 12 else []

    # ---- 文面
    lines: list[str] = []
    if first_run or a_first:
        lines.append("✅ 初回チェック完了")
        if assignments is not None:
            pending = [a for a in assignments if not a.submitted]
            week = [a for a in pending if a.days_left(today) is not None and 0 <= a.days_left(today) <= 7]
            lines.append(f"未提出の課題 {len(pending)}件（うち7日以内に締切 {len(week)}件）")
        if first_run:
            unread = sum(1 for m in messages if m.unread)
            lines.append(f"未読メッセージ {unread}件")
        lines.append("これからは締切が近いものと新しいものだけ知らせます。")

    if a_due:
        lines.append("")
        lines.append("📝 締切が近い未提出の課題")
        for a, when in a_due:
            lines.append(f"・{when} {_due_label(a)}")
            lines.append(f"　{a.course_short}｜{_short(a.title, 40)}")

    if a_open:
        lines.append("")
        lines.append("🔓 今日から提出できる課題")
        for a in a_open[:MAX_LIST]:
            lines.append(f"・{a.course_short}｜{_short(a.title, 40)}（締切 {_due_label(a)}）")

    if a_new:
        lines.append("")
        lines.append(f"🆕 新しい課題 {len(a_new)}件")
        for a in a_new[:MAX_LIST]:
            lines.append(f"・{a.course_short}｜{_short(a.title, 40)}（締切 {_due_label(a)}）")
        if len(a_new) > MAX_LIST:
            lines.append(f"　ほか{len(a_new) - MAX_LIST}件")

    if due_soon:
        lines.append("")
        lines.append("📌 連絡に書かれた締切・小テスト")
        for d in due_soon:
            t = f" {d.time}" if d.time else ""
            lines.append(f"・{_when(d.days_left(today))} {format_date(d.due)}{t}【{d.kind}】")
            lines.append(f"　{_short(d.title)}（{d.sender}）")

    if new_to_show:
        lines.append("")
        lines.append(f"📩 新着メッセージ {len(new_to_show)}件")
        for m in new_to_show[:MAX_LIST]:
            clip = "📎" if m.has_attachment else ""
            lines.append(f"・{format_date(m.date)} {clip}{_short(m.title)}（{m.sender}）")
        if len(new_to_show) > MAX_LIST:
            lines.append(f"　ほか{len(new_to_show) - MAX_LIST}件")

    if todays:
        lines.append("")
        lines.append("📅 今日の予定")
        for s in todays:
            lines.append(f"・{_short(s.text, 60)}")

    if not lines:
        return None
    header = f"📚 KITポータル {now:%m/%d %H:%M}"
    return "\n".join([header, *lines]).strip()


def build_tomorrow_report(
    assignments: list[Assignment],
    state: State,
    now: datetime,
    weekly_courses: list[str] | None = None,
    weekly_days: int = 0,
) -> str | None:
    """「明日が締切で未提出の課題」の通知文。なければ None（送らない）。

    PD の個人課題のように締切が学期末になっている毎週の課題は、weekly_due() の目安で扱い、
    ・出てすぐ（受付開始から2日以内）に「新しく出た」
    ・目安の前日に「明日が締切」
    ・目安を過ぎても未提出なら1回だけ「目安を過ぎた」
    を知らせる。同じ知らせを二度送らないよう、送ったものは state に記録する。
    """
    tomorrow = now.date() + timedelta(days=1)
    courses = weekly_courses or []
    reminded = set(state.reminded)

    def first_time(key: str) -> bool:
        if key in reminded:
            return False
        reminded.add(key)
        state.reminded.append(key)
        return True

    due: list[tuple[Assignment, datetime, bool]] = []  # (課題, 締切, 目安かどうか)
    opened: list[tuple[Assignment, datetime]] = []
    late: list[tuple[Assignment, datetime]] = []
    for a in sorted(assignments, key=lambda x: (x.end or datetime.max, x.course_short, x.title)):
        if a.submitted:
            continue
        if a.end is not None and a.end.date() == tomorrow:
            if first_time(f"t:{a.key}:{tomorrow.isoformat()}"):
                due.append((a, a.end, False))
            continue
        target = weekly_due(a, courses, weekly_days)
        if target is None or a.start is None or a.start > now:
            continue
        if target.date() == tomorrow:
            if first_time(f"w:{a.key}:due"):
                due.append((a, target, True))
        elif target <= now:
            if first_time(f"w:{a.key}:late"):
                late.append((a, target))
        elif a.start >= now - timedelta(days=2):
            if first_time(f"w:{a.key}:open"):
                opened.append((a, target))

    if not (due or opened or late):
        return None
    sections: list[str] = []
    if due:
        due.sort(key=lambda x: (x[1], x[0].course_short, x[0].title))
        lines = [f"📝 明日 {format_date(tomorrow)} が締切の課題（未提出 {len(due)}件）"]
        for a, when, is_target in due:
            lines.append(f"・{when:%H:%M}まで{'（目安）' if is_target else ''}｜{a.course_short}")
            lines.append(f"　{_short(a.title, 40)}")
        if any(t for _, _, t in due):
            lines.append(f"※（目安）はポータル上の締切が学期末の毎週の課題。出てから{weekly_days}日後で数えています")
        sections.append("\n".join(lines))
    if opened:
        lines = [f"🆕 毎週の課題が出ました（{len(opened)}件）"]
        for a, when in opened:
            lines.append(f"・{a.course_short}")
            lines.append(f"　{_short(a.title, 40)}（目安 {format_date(when.date())} {when:%H:%M}）")
        sections.append("\n".join(lines))
    if late:
        lines = [f"⚠️ 目安を過ぎてまだ未提出（{len(late)}件）"]
        for a, when in late:
            lines.append(f"・{a.course_short}")
            lines.append(f"　{_short(a.title, 40)}（目安 {format_date(when.date())} {when:%H:%M}）")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _notify_error(settings: Settings, state: State, text: str, today: date) -> None:
    if not settings.line_enabled or state.last_error_notice == today.isoformat():
        return
    try:
        push_text(settings.line_token, settings.line_user_id, f"⚠️ KITポータル通知\n{text}")
        state.last_error_notice = today.isoformat()
    except LineError:
        log.exception("エラー通知の送信にも失敗")


def run(settings: Settings, dry_run: bool = False) -> int:
    """終了コード 0=正常 1=エラー 2=ログイン停止中。"""
    state_path = settings.data_dir / "state.json"
    state = load_state(state_path)
    now = datetime.now()

    # パスワード違いで何度も失敗するとアカウントがロックされる恐れがあるので止める
    if state.login_blocked_at:
        env_mtime = ENV_FILE.stat().st_mtime if ENV_FILE.exists() else 0
        if env_mtime <= state.login_blocked_at:
            log.warning("前回ログインに失敗したため停止中。.env を直すか `python -m kitportal unblock` で再開")
            return 2
        state.login_blocked_at = None

    tomorrow_mode = settings.notify_mode == "tomorrow"
    assignments: list[Assignment] | None = None
    assign_error: str | None = None
    messages: list[Message] = []
    schedule: list[ScheduleItem] = []
    try:
        with portal_session(settings) as s:
            if tomorrow_mode:
                # 課題状況照会だけ見る（トップのメッセージは読まない）
                assignments = parse_assignments(s.assignments_html())
            else:
                html = s.top_html()
                try:
                    assignments = parse_assignments(s.assignments_html())
                except LayoutChanged as e:
                    assign_error = str(e)
                    log.error("課題一覧を読めませんでした: %s", e)
                messages = parse_messages(html, now.date())
                schedule = parse_week_schedule(html, now.date())
    except LoginError as e:
        log.error("%s", e)
        state.login_blocked_at = time.time()
        _notify_error(
            settings, state,
            f"{e}\nアカウントロックを避けるため自動実行を止めました。.env を直すと再開します。",
            now.date(),
        )
        if not dry_run:
            save_state(state_path, state)
        return 1
    except LayoutChanged as e:
        log.error("画面構成が想定と違います: %s", e)
        _notify_error(settings, state, f"ポータルの画面が読み取れませんでした（{e}）。data/debug を確認してください。", now.date())
        if not dry_run:
            save_state(state_path, state)
        return 1
    except Exception as e:  # noqa: BLE001 - ネットワーク断なども含めて知らせる
        log.exception("取得に失敗")
        _notify_error(settings, state, f"ポータルの確認に失敗しました: {type(e).__name__}", now.date())
        if not dry_run:
            save_state(state_path, state)
        return 1

    if tomorrow_mode:
        pending = [a for a in assignments if not a.submitted]
        log.info("課題 %d件（未提出 %d件）", len(assignments), len(pending))
        report = build_tomorrow_report(
            assignments, state, now, settings.weekly_courses, settings.weekly_due_days
        )
    else:
        log.info(
            "メッセージ %d件（未読 %d件）、予定 %d件、課題 %s件",
            len(messages), sum(m.unread for m in messages), len(schedule),
            "?" if assignments is None else len(assignments),
        )
        report = build_report(messages, schedule, state, settings, now, assignments)
    state.last_run = now.isoformat(timespec="seconds")

    if report is None:
        log.info("知らせることはありません")
    elif dry_run or not settings.line_enabled:
        print(report)
    else:
        try:
            push_text(settings.line_token, settings.line_user_id, report)
        except LineError:
            log.exception("LINE 送信に失敗")
            return 1  # state を保存しない → 次回もう一度送る

    if assign_error and not dry_run:
        _notify_error(settings, state, f"課題一覧（課題状況照会）が読めませんでした: {assign_error}", now.date())

    if not dry_run:
        save_state(state_path, state)
    return 0 if assign_error is None else 1
