"""解析と通知文作成のテスト（ログイン不要）。

  python -m pytest tests          または
  python tests/test_parsers.py
"""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kitportal.config import Settings  # noqa: E402
from kitportal.notifier import build_report  # noqa: E402
from kitportal.parsers import (  # noqa: E402
    extract_deadlines,
    is_logged_in_page,
    parse_messages,
    parse_notices,
    parse_week_schedule,
)
from kitportal.state import State  # noqa: E402

HTML = (Path(__file__).parent / "fixtures" / "sample_top.html").read_text(encoding="utf-8")
TODAY = date(2026, 12, 2)


def _settings(**kw) -> Settings:
    return Settings(kit_id="x", kit_password="x", data_dir=Path("/tmp"), **kw)


def test_logged_in():
    assert is_logged_in_page(HTML)


def test_messages():
    ms = parse_messages(HTML, TODAY)
    assert len(ms) == 5
    assert ms[0].unread and ms[0].has_attachment
    assert ms[0].sender == "工大 太郎"
    assert not ms[3].unread
    assert ms[4].date == date(2026, 3, 31)  # 年をまたがない過去日付


def test_deadlines():
    ds = {d.title: d for d in extract_deadlines(parse_messages(HTML, TODAY))}
    rep = ds["【レポート】第5回課題の提出は12/05 17:00まで"]
    assert rep.due == date(2026, 12, 5) and rep.time == "17:00" and rep.kind == "締切"
    quiz = ds["サンプル数学の小テスト(12/7)"]
    assert quiz.due == date(2026, 12, 7) and quiz.kind == "小テスト・試験"
    assert "第9回授業(12/1)はオンデマンドで実施します" not in ds  # 締切ではない
    muted = extract_deadlines(parse_messages(HTML, TODAY), ["進路開発センター"])
    assert all("インターン" not in d.title for d in muted)


def test_year_rollover():
    from kitportal.parsers import Message

    m = Message(date=date(2026, 12, 20), title="レポート提出 1/10まで", sender="a", unread=True, has_attachment=False)
    assert extract_deadlines([m])[0].due == date(2027, 1, 10)


def test_schedule_and_notices():
    sch = parse_week_schedule(HTML, TODAY)
    assert len(sch) == 1 and sch[0].date == TODAY and "中間発表" in sch[0].text
    ns = parse_notices(HTML, TODAY)
    assert len(ns) == 1 and ns[0].title == "学内イベントのお知らせ"


def test_report_flow():
    st = State()
    msgs = parse_messages(HTML, TODAY)
    sch = parse_week_schedule(HTML, TODAY)
    s = _settings()

    # 初回：新着は並べず、近い締切（3日以内）だけ知らせる
    r1 = build_report(msgs, sch, st, s, datetime(2026, 12, 2, 7, 30))
    assert "初回チェック完了" in r1
    assert "第5回課題" in r1 and "あと3日" in r1
    assert "新着メッセージ" not in r1
    st.last_run = "x"

    # 同じ日の夜：変化なし → 送らない
    assert build_report(msgs, sch, st, s, datetime(2026, 12, 2, 19, 30)) is None

    # 2日後：締切前日リマインド + 新着1件
    from kitportal.parsers import Message

    new = Message(date=date(2026, 12, 4), title="休講のお知らせ", sender="工大 太郎", unread=True, has_attachment=False)
    r3 = build_report([new, *msgs], [], st, s, datetime(2026, 12, 4, 7, 30))
    assert "明日" in r3 and "第5回課題" in r3
    assert "新着メッセージ 1件" in r3 and "休講" in r3

    # 同じ段階は二度知らせない
    assert build_report([new, *msgs], [], st, s, datetime(2026, 12, 4, 19, 30)) is None


ASSIGN_HTML = (Path(__file__).parent / "fixtures" / "sample_assignments.html").read_text(encoding="utf-8")


def test_assignments_parse():
    from kitportal.parsers import parse_assignments

    items = parse_assignments(ASSIGN_HTML)
    assert len(items) == 7
    w08 = next(a for a in items if a.title == "宿題w08")
    assert w08.course_short == "サンプルOS" and not w08.submitted
    assert w08.end == datetime(2026, 12, 2, 23, 59)
    assert next(a for a in items if a.title == "宿題w02").submitted
    pd = next(a for a in items if a.title.startswith("課題2：9w-1"))
    assert pd.course_short == "サンプル実践（実験）"


def test_assignment_report_flow():
    from kitportal.parsers import parse_assignments

    items = parse_assignments(ASSIGN_HTML)
    st = State()
    s = _settings()
    msgs = parse_messages(HTML, TODAY)

    # 12/2 朝の初回：今日締切の w08 と、3日以内のもの（なし）を知らせる
    r1 = build_report(msgs, [], st, s, datetime(2026, 12, 2, 7, 30), items)
    assert "初回チェック完了" in r1 and "未提出の課題 5件" in r1
    assert "今日 12/02(水) 23:59" in r1 and "宿題w08" in r1
    assert "新しい課題" not in r1
    st.last_run = "2026-12-02T07:30:00"

    # 同じ日の夜：w08 がまだ未提出なら「今夜」でもう一度
    r2 = build_report(msgs, [], st, s, datetime(2026, 12, 2, 19, 30), items)
    assert "今夜" in r2 and "宿題w08" in r2
    st.last_run = "2026-12-02T19:30:00"
    assert build_report(msgs, [], st, s, datetime(2026, 12, 2, 19, 40), items) is None

    # 12/4 朝：レポート5 が3日前、PD の 9w-1 が今日から受付、新しい課題が1件
    from kitportal.parsers import Assignment

    extra = Assignment(course="サンプル数学 2CC3", kind="レポート課題", title="演習3",
                       start=datetime(2026, 12, 3, 9, 0), end=datetime(2026, 12, 20, 23, 59), status="未提出")
    r3 = build_report(msgs, [], st, s, datetime(2026, 12, 4, 7, 30), [*items, extra])
    assert "あと3日" in r3 and "レポート5" in r3
    assert "あと2日" not in r3  # 組込み w09 は 12/8（あと4日）なのでまだ
    assert "今日から提出できる課題" in r3 and "9w-1" in r3
    assert "新しい課題 1件" in r3 and "演習3" in r3

    # 提出済みになったものは知らせない
    st.last_run = "2026-12-04T07:30:00"
    w09 = next(a for a in items if a.title == "w09")
    w09.status = "提出済"
    r4 = build_report(msgs, [], st, s, datetime(2026, 12, 7, 7, 30), [*items, extra])
    assert "サンプル組込み" not in (r4 or "")  # 提出済みの組込み w09 は出ない
    assert "宿題w09" in r4  # OS の宿題w09（12/9）は未提出なのであと2日で出る


def test_tomorrow_mode():
    from kitportal.notifier import build_tomorrow_report
    from kitportal.parsers import parse_assignments

    items = parse_assignments(ASSIGN_HTML)
    st = State()

    # 12/1 9:00 → 明日 12/2 締切の宿題w08 だけ
    r = build_tomorrow_report(items, st, datetime(2026, 12, 1, 9, 0))
    assert "明日 12/02(水) が締切の課題（未提出 1件）" in r
    assert "23:59まで｜サンプルOS" in r and "宿題w08" in r
    assert "レポート5" not in r
    # 同じ日にもう一度動いても送らない
    assert build_tomorrow_report(items, st, datetime(2026, 12, 1, 9, 30)) is None
    # 12/2 → 明日 12/3 締切はないので送らない
    assert build_tomorrow_report(items, st, datetime(2026, 12, 2, 9, 0)) is None
    # 12/6 → 明日 12/7 のレポート5
    r = build_tomorrow_report(items, st, datetime(2026, 12, 6, 9, 0))
    assert "レポート5" in r and "未提出 1件" in r
    # 12/7 → 明日 12/8 の w09 は提出済みなら送らない
    next(a for a in items if a.title == "w09").status = "提出済"
    assert build_tomorrow_report(items, st, datetime(2026, 12, 7, 9, 0)) is None



def test_weekly_assignments():
    """PD の個人課題（締切が学期末）は、受付開始から7日後を目安に通知する。"""
    from kitportal.notifier import build_tomorrow_report
    from kitportal.parsers import Assignment, weekly_due

    pd = "プロジェクトデザイン実践（実験）（情報工学科・知能情報システム学科） 2CC全，2CA1"
    w10 = Assignment(pd, "レポート課題", "課題2：10w-1試作検証活動まとめ６",
                     datetime(2026, 12, 11, 8, 0), datetime(2027, 2, 27, 8, 0), "未提出")
    w11 = Assignment(pd, "レポート課題", "課題2：11w-1試作検証活動まとめ７",
                     datetime(2026, 12, 18, 8, 0), datetime(2027, 2, 27, 8, 0), "未提出")
    team = Assignment(pd, "プロジェクトデザイン チーム課題", "課題1：工程表に活動実績を記入",
                      datetime(2026, 12, 18, 8, 0), datetime(2027, 2, 27, 8, 0), "未提出")
    os_hw = Assignment("サンプルOS 2CC3", "レポート課題", "宿題w11",
                       datetime(2026, 12, 10, 12, 0), datetime(2026, 12, 18, 23, 59), "未提出")
    items = [w10, w11, team, os_hw]
    C = ["プロジェクトデザイン"]

    assert weekly_due(w10, C, 7) == datetime(2026, 12, 18, 8, 0)
    assert weekly_due(team, C, 7) is None       # チーム課題は対象外
    assert weekly_due(os_hw, C, 7) is None      # 普通の課題は対象外
    assert weekly_due(w10, C, 0) is None        # 0 なら無効
    assert weekly_due(w10, [], 7) is None

    st = State()
    # 設定なし（従来どおり）なら PD は出ない
    old = build_tomorrow_report(items, State(), datetime(2026, 12, 17, 9, 0))
    assert "宿題w11" in old and "プロジェクトデザイン" not in old
    # 12/12 9:00 → 10w-1 は出てから2日以内なので「出ました」
    r = build_tomorrow_report(items, st, datetime(2026, 12, 12, 9, 0), C, 7)
    assert "🆕 毎週の課題が出ました（1件）" in r and "10w-1" in r and "目安 12/18(金) 08:00" in r
    assert "11w-1" not in r                     # まだ受付前
    assert build_tomorrow_report(items, st, datetime(2026, 12, 13, 9, 0), C, 7) is None
    # 12/17 9:00 → 明日 12/18 が目安の 10w-1 と、本当の締切の宿題w11
    r = build_tomorrow_report(items, st, datetime(2026, 12, 17, 9, 0), C, 7)
    assert "未提出 2件" in r
    assert "08:00まで（目安）｜プロジェクトデザイン実践（実験）" in r
    assert "23:59まで｜サンプルOS" in r and "※（目安）" in r
    assert build_tomorrow_report(items, st, datetime(2026, 12, 17, 9, 30), C, 7) is None
    # 12/18 9:00 → 11w-1 が出た。10w-1 はまだ未提出で目安を過ぎた
    r = build_tomorrow_report(items, st, datetime(2026, 12, 18, 9, 0), C, 7)
    assert "🆕" in r and "11w-1" in r
    assert "⚠️ 目安を過ぎてまだ未提出（1件）" in r and "10w-1" in r
    assert "工程表" not in r
    # 目安超過は1回だけ
    r = build_tomorrow_report(items, st, datetime(2026, 12, 19, 9, 0), C, 7)
    assert r is None
    # 提出済みになったら何も送らない
    w11.status = "提出済"
    assert build_tomorrow_report(items, st, datetime(2026, 12, 24, 9, 0), C, 7) is None

def test_submission_rules():
    import os
    import tempfile
    import time
    from kitportal.parsers import parse_assignments, parse_report_entry
    from kitportal.submission import (SubmissionError, create_text_pending, resolve_inbox_file, take_pending)
    from kitportal.submitter import check_submittable

    items = {a.title: a for a in parse_assignments(ASSIGN_HTML)}
    w09 = items["宿題w09"]
    assert w09.open_year == "2026" and w09.risyu_code == "C0001" and w09.is_report

    entry = parse_report_entry((Path(__file__).parent / "fixtures" / "sample_report_entry.html").read_text(encoding="utf-8"))
    assert entry.title == "サンプル宿題" and entry.description == "PDFファイルを提出すること．"
    assert entry.file_questions == ["1"] and entry.other_questions == []

    now = datetime(2026, 12, 3, 12, 0)

    def refused(fn):
        try:
            fn()
        except SubmissionError as e:
            return str(e)
        raise AssertionError("止まるはずが止まらなかった")

    check_submittable(w09, now, "宿題w09")  # 受付中・未提出なら通る
    assert "一致しません" in refused(lambda: check_submittable(w09, now, "宿題w10"))
    assert "提出済み" in refused(lambda: check_submittable(items["宿題w02"], now))
    assert "期間外" in refused(lambda: check_submittable(w09, datetime(2026, 12, 10), None))
    assert "レポート課題だけ" in refused(lambda: check_submittable(items["課題1：8w-2再計画シート完成"], now))

    with tempfile.TemporaryDirectory() as d:
        s = Settings(kit_id="x", kit_password="x", data_dir=Path(d))
        os.environ["SUBMIT_INBOX"] = str(Path(d) / "box")
        box = Path(d) / "box"
        box.mkdir()
        (box / "r.pdf").write_bytes(b"%PDF-1.4 test")
        (box / "bad.exe").write_bytes(b"MZ")
        old = time.time() - 60
        os.utime(box / "r.pdf", (old, old))
        os.utime(box / "bad.exe", (old, old))
        assert resolve_inbox_file(s, "r.pdf").name == "r.pdf"
        assert "フォルダ" in refused(lambda: resolve_inbox_file(s, "../r.pdf"))
        assert "ありません" in refused(lambda: resolve_inbox_file(s, "nothing.pdf"))
        assert "提出できない" in refused(lambda: resolve_inbox_file(s, "bad.exe"))
        (box / "new.pdf").write_bytes(b"%PDF new")  # 置いたばかり（同期中かもしれない）
        assert "途中" in refused(lambda: resolve_inbox_file(s, "new.pdf"))

        p, code = create_text_pending(s, assignment_key="k", course="c", title="t", file_name="a.c", content="int x;")
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(4):
            assert "違います" in refused(lambda: take_pending(s, p.id, wrong))
        assert "取り消しました" in refused(lambda: take_pending(s, p.id, wrong))
        assert "見つかりません" in refused(lambda: take_pending(s, p.id, code))  # 5回間違えたら正しいコードでもだめ
        p2, code2 = create_text_pending(s, assignment_key="k", course="c", title="t", file_name="a.txt", content="hi")
        assert take_pending(s, p2.id, code2).file_name == "a.txt"
        assert "使えない" in refused(lambda: create_text_pending(s, assignment_key="k", course="c", title="t", file_name="../x.txt", content="hi"))
        assert "だけです" in refused(lambda: create_text_pending(s, assignment_key="k", course="c", title="t", file_name="x.pdf", content="hi"))
        del os.environ["SUBMIT_INBOX"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
