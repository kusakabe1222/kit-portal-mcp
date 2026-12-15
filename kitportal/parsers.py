"""ポータルの HTML から連絡・予定・締切を取り出す。

ブラウザで表示し終わった後の HTML（Playwright の page.content() や、
Chrome の「名前を付けて保存」で保存したファイル）を対象にしている。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup, Tag


class LayoutChanged(Exception):
    """ポータルの画面構成が想定と違うとき（仕様変更の可能性）。"""


WEEKDAYS = "月火水木金土日"

# ---------------------------------------------------------------- データ型


@dataclass
class Message:
    """個人宛てメッセージ（学生連絡・授業連絡など）。"""

    date: date
    title: str
    sender: str
    unread: bool
    has_attachment: bool

    @property
    def key(self) -> str:
        raw = f"{self.date.isoformat()}|{self.title}|{self.sender}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["date"] = self.date.isoformat()
        d["key"] = self.key
        return d


@dataclass
class Notice:
    """共通告知。"""

    date: date
    title: str
    sender: str
    unread: bool
    has_attachment: bool

    def to_dict(self) -> dict:
        d = asdict(self)
        d["date"] = self.date.isoformat()
        return d


@dataclass
class ScheduleItem:
    """「1週間の予定」の1件。"""

    date: date
    text: str

    def to_dict(self) -> dict:
        return {"date": self.date.isoformat(), "text": self.text}


@dataclass
class Deadline:
    """締切・小テストなど、日付つきで気にすべきもの。"""

    due: date
    kind: str  # "締切" / "小テスト・試験"
    title: str
    sender: str
    source_key: str
    time: str | None = None

    @property
    def key(self) -> str:
        raw = f"{self.source_key}|{self.due.isoformat()}|{self.kind}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def days_left(self, today: date) -> int:
        return (self.due - today).days

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "due": self.due.isoformat(),
            "time": self.time,
            "kind": self.kind,
            "title": self.title,
            "sender": self.sender,
            "source_key": self.source_key,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Deadline":
        return cls(
            due=date.fromisoformat(d["due"]),
            kind=d["kind"],
            title=d["title"],
            sender=d.get("sender", ""),
            source_key=d.get("source_key", ""),
            time=d.get("time"),
        )


@dataclass
class Assignment:
    """「課題状況照会」（eシラバス）の課題1件。"""

    course: str
    kind: str
    title: str
    start: datetime | None
    end: datetime | None
    status: str
    score: str = ""
    open_year: str | None = None  # 「照会」ボタンの openESyllabus('2026','C0123456789') の年度
    risyu_code: str | None = None  # 同じく履修コード（科目の eシラバスを開くのに使う）

    @property
    def is_report(self) -> bool:
        """提出ツールが扱える「レポート課題」かどうか。"""
        return self.kind.replace("　", "").strip() == "レポート課題"

    def is_open(self, now: datetime) -> bool:
        """今が提出期間中かどうか。"""
        return (self.start is None or self.start <= now) and (self.end is None or now <= self.end)

    @property
    def submitted(self) -> bool:
        # 「提出済」「提出済(遅延)」などを提出済みとみなす。「未提出」は含まない
        return "済" in self.status

    @property
    def course_short(self) -> str:
        """「ソフトウェアデザイン 2CC3」→「ソフトウェアデザイン」のようにクラス名を外す。"""
        s = re.sub(r"\s+\S*\d\S*$", "", self.course).strip()
        s = re.sub(r"（[^）]*学科[^）]*）", "", s)  # （情報工学科・…）のような長い注記を外す
        return s or self.course

    @property
    def key(self) -> str:
        start = self.start.isoformat() if self.start else ""
        raw = f"{self.course}|{self.title}|{start}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def days_left(self, today: date) -> int | None:
        return None if self.end is None else (self.end.date() - today).days

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "course": self.course,
            "course_short": self.course_short,
            "kind": self.kind,
            "title": self.title,
            "start": self.start.isoformat(timespec="minutes") if self.start else None,
            "end": self.end.isoformat(timespec="minutes") if self.end else None,
            "status": self.status,
            "submitted": self.submitted,
            "score": self.score,
            "can_submit_with_tool": self.is_report and self.risyu_code is not None,
        }


WEEKLY_MIN_SPAN_DAYS = 21  # 受付期間がこれより長い課題だけを「毎週の課題」とみなす


def weekly_due(a: "Assignment", courses: list[str], days: int) -> datetime | None:
    """毎週出る個人課題（PD など）の「実質の締切」の目安を返す。当てはまらなければ None。

    PD の個人課題はポータル上の締切がどれも学期末なので、そのままだと締切の通知が来ない。
    科目名に courses のどれかを含み、受付期間が長いレポート課題なら、受付開始から days 日後を目安にする。
    """
    if not courses or days <= 0 or a.start is None or a.end is None or not a.is_report:
        return None
    if not any(c and c in a.course for c in courses):
        return None
    if a.end - a.start < timedelta(days=WEEKLY_MIN_SPAN_DAYS):
        return None
    due = a.start + timedelta(days=days)
    return due if due < a.end else None


# ---------------------------------------------------------------- 共通処理


def _text(el: Tag | None) -> str:
    if el is None:
        return ""
    s = el.get_text(" ", strip=True)
    s = s.replace("　", " ")
    return re.sub(r"\s+", " ", s).strip()


def _has_img(el: Tag | None, filename: str) -> bool:
    if el is None:
        return False
    return any((img.get("src") or "").endswith(filename) for img in el.find_all("img"))


_MD_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")


def _past_date(month: int, day: int, today: date) -> date:
    """一覧の日付（過去の日付のはず）に年を補う。"""
    d = date(today.year, month, day)
    if d > today + timedelta(days=1):
        d = date(today.year - 1, month, day)
    return d


def _near_date(month: int, day: int, today: date) -> date:
    """今週の予定など、今日に近い日付に年を補う。"""
    d = date(today.year, month, day)
    if d < today - timedelta(days=180):
        d = date(today.year + 1, month, day)
    elif d > today + timedelta(days=180):
        d = date(today.year - 1, month, day)
    return d


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def is_logged_in_page(html: str) -> bool:
    s = _soup(html)
    return s.find("form", attrs={"name": "loginform"}) is None and s.find(id="KITPC0200") is not None


# ---------------------------------------------------------------- 連絡・告知・予定


def parse_messages(html: str, today: date) -> list[Message]:
    """トップページの「〇〇さんへのメッセージ」一覧を読む。"""
    s = _soup(html)
    tbody = s.find("tbody", id="Kitpc0200ListPC")
    if tbody is None:
        raise LayoutChanged("メッセージ一覧（#Kitpc0200ListPC）が見つかりません")

    messages: list[Message] = []
    for tr in tbody.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 6:
            continue
        m = _MD_RE.search(_text(tds[1]))
        if not m:
            continue
        try:
            d = _past_date(int(m.group(1)), int(m.group(2)), today)
        except ValueError:
            continue
        title = _text(tds[4])
        if not title:
            continue
        messages.append(
            Message(
                date=d,
                title=title,
                sender=_text(tds[5]),
                unread=_has_img(tds[2], "notread.png"),
                has_attachment=_has_img(tds[3], "file.png"),
            )
        )
    return messages


def parse_notices(html: str, today: date) -> list[Notice]:
    """トップページの「共通告知」一覧を読む。"""
    s = _soup(html)
    tbody = s.find("tbody", id="Kitpc0300List")
    if tbody is None:
        return []
    notices: list[Notice] = []
    for tr in tbody.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 6:
            continue
        m = _MD_RE.search(_text(tds[1]))
        if not m:
            continue
        try:
            d = _past_date(int(m.group(1)), int(m.group(2)), today)
        except ValueError:
            continue
        title = _text(tds[4])
        if not title:
            continue
        notices.append(
            Notice(
                date=d,
                title=title,
                sender=_text(tds[5]),
                unread=_has_img(tds[2], "notread.png"),
                has_attachment=_has_img(tds[3], "file.png"),
            )
        )
    return notices


def parse_week_schedule(html: str, today: date) -> list[ScheduleItem]:
    """「1週間の予定」を読む。予定のない日は返さない。"""
    s = _soup(html)
    tbody = s.find("tbody", id="Kitpc0400List")
    if tbody is None:
        return []
    items: list[ScheduleItem] = []
    current: date | None = None
    for tr in tbody.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if not tds:
            continue
        cells = [_text(td) for td in tds]
        m = _MD_RE.fullmatch(re.sub(r"\s*\(.\)\s*$", "", cells[0])) if cells[0] else None
        if m:
            try:
                current = _near_date(int(m.group(1)), int(m.group(2)), today)
            except ValueError:
                current = None
            rest = cells[1:]
        else:
            rest = cells  # 同じ日の2件目以降（日付セルが結合されている場合）
        if current is None:
            continue
        rest = [c for c in rest if c and c != "予定はありません"]
        if rest:
            items.append(ScheduleItem(date=current, text=" / ".join(rest)))
    return items


# ---------------------------------------------------------------- 課題状況照会

_DT_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")

# 列の見出し → 既定の位置（見出しが見つからないときに使う）
_ASSIGN_COLS = {
    "授業名": 0,
    "課題の種類": 1,
    "課題名": 2,
    "提出開始日時": 3,
    "提出終了日時": 4,
    "提出状況": 5,
    "採点結果": 6,
}


def _parse_dt(text: str) -> datetime | None:
    m = _DT_RE.search(text)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    try:
        return datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


def parse_assignments(html: str) -> list[Assignment]:
    """「課題状況照会」画面（#DTDashboardMyList）の課題一覧を読む。

    画面は10件ずつのページ送りなので、取得時に全件表示へ切り替えてから渡すこと
    （portal.PortalSession.assignments_html がそうしている）。
    """
    s = _soup(html)
    table = s.find("table", id="DTDashboardMyList")
    if table is None:
        raise LayoutChanged("課題一覧（#DTDashboardMyList）が見つかりません")

    # 見出しの並びから列の位置を決める（スクロール用に見出しが別の表に分かれていても探す）
    cols = dict(_ASSIGN_COLS)
    for tr in s.find_all("tr"):
        names = [_text(th) for th in tr.find_all("th")]
        if "提出終了日時" in names and "課題名" in names:
            cols = {k: names.index(k) for k in _ASSIGN_COLS if k in names}
            break

    body = table.find("tbody") or table
    result: list[Assignment] = []
    for tr in body.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 5 or any("dataTables_empty" in (td.get("class") or []) for td in tds):
            continue

        def cell(name: str) -> str:
            i = cols.get(name)
            return _text(tds[i]) if i is not None and i < len(tds) else ""

        title = cell("課題名")
        if not title:
            continue
        m = _OPEN_RE.search(str(tr))
        result.append(
            Assignment(
                course=cell("授業名"),
                kind=cell("課題の種類"),
                title=title,
                start=_parse_dt(cell("提出開始日時")),
                end=_parse_dt(cell("提出終了日時")),
                status=cell("提出状況"),
                score=cell("採点結果"),
                open_year=m.group(1) if m else None,
                risyu_code=m.group(2) if m else None,
            )
        )
    return result


_OPEN_RE = re.compile(r"openESyllabus\(\s*'(\d{4})'\s*,\s*'([A-Za-z0-9]+)'\s*\)")


# ---------------------------------------------------------------- レポート提出画面（eシラバス）


@dataclass
class ReportEntryInfo:
    """「レポート登録」画面（#ReportEntry）から読んだ内容。"""

    title: str
    description: str
    file_questions: list[str]  # ファイルで答える設問の番号（"1" など）
    other_questions: list[str]  # ファイル以外（文章入力など）で答える設問の番号


def parse_report_summary(html: str) -> dict:
    """「レポート提出」画面（#ReportSummary）からレポート名・提出状況・提出期間を読む。"""
    s = _soup(html)
    text = s.get_text("\n", strip=True)

    def after(label: str) -> str:
        m = re.search(rf"{label}\s*\n\s*([^\n]+)", text)
        return m.group(1).strip() if m else ""

    return {"title": after("レポート名"), "status": after("提出状況"), "period": after("提出期間")}


def parse_report_entry(html: str) -> ReportEntryInfo:
    s = _soup(html)
    form = s.find("form", id="ReportEntry")
    if form is None:
        raise LayoutChanged("レポート登録の入力欄（#ReportEntry）が見つかりません")
    title_el = form.find(class_="PortfolioTitle")
    title = _text(title_el)
    desc_el = title_el.find_next_sibling("div") if title_el else None
    description = ""
    if desc_el is not None:
        clone = BeautifulSoup(str(desc_el), "html.parser")
        for t in clone.find_all(["table", "input", "script"]):
            t.decompose()
        description = clone.get_text("\n", strip=True)
    file_q, other_q = [], []
    for inp in form.find_all("input", attrs={"name": re.compile(r"^ANSWER_TYPE\.")}):
        no = inp["name"].split(".", 1)[1]
        (file_q if inp.get("value") == "7" else other_q).append(no)
    return ReportEntryInfo(title=title, description=description, file_questions=file_q, other_questions=other_q)


# ---------------------------------------------------------------- 締切の抽出

DEADLINE_WORDS = ("〆切", "〆", "締切", "締め切り", "しめきり", "期限", "提出", "まで")
EXAM_WORDS = ("小テスト", "テスト", "試験", "クイズ")

_DATE_PATTERNS = [
    re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])"),
    re.compile(r"(\d{1,2})月(\d{1,2})日"),
]
_TIME_RE = re.compile(r"^\s*(?:\([^)]{1,3}\))?\s*(\d{1,2}):(\d{2})")


def _find_dates(text: str) -> list[tuple[int, int, int, str | None]]:
    """(位置, 月, 日, 時刻) のリスト。"""
    found = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            month, day = int(m.group(1)), int(m.group(2))
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            t = _TIME_RE.match(text[m.end():])
            time = f"{int(t.group(1)):02d}:{t.group(2)}" if t else None
            found.append((m.start(), month, day, time))
    found.sort()
    return found


def classify(title: str) -> str | None:
    if any(w in title for w in DEADLINE_WORDS):
        return "締切"
    if any(w in title for w in EXAM_WORDS):
        return "小テスト・試験"
    return None


def extract_deadlines(messages: list[Message], mute_senders: list[str] | None = None) -> list[Deadline]:
    """メッセージの件名から締切・小テストの日付を拾う。

    件名に「〆切」「締め切り」「提出」などがあれば最後の日付を締切、
    「小テスト」「試験」などがあれば最初の日付を実施日とみなす。
    件名に日付がないものは拾わない。
    """
    mute = mute_senders or []
    result: list[Deadline] = []
    for msg in messages:
        if any(m in msg.sender for m in mute):
            continue
        norm = unicodedata.normalize("NFKC", msg.title)
        kind = classify(norm)
        if kind is None:
            continue
        dates = _find_dates(norm)
        if not dates:
            continue
        _, month, day, time = dates[-1] if kind == "締切" else dates[0]
        try:
            due = date(msg.date.year, month, day)
        except ValueError:
            continue
        if due < msg.date - timedelta(days=31):
            due = date(msg.date.year + 1, month, day)
        result.append(
            Deadline(due=due, kind=kind, title=msg.title, sender=msg.sender, source_key=msg.key, time=time)
        )
    return result


def format_date(d: date) -> str:
    return f"{d.month:02d}/{d.day:02d}({WEEKDAYS[d.weekday()]})"
