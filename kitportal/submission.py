"""課題提出の安全装置。

二つの入口がある。

1. 提出ボックス（本人が入れたファイル）
   SUBMIT_INBOX のフォルダに本人が置いたファイルは「本人が添付したもの」とみなし、
   確認コードなしで提出できる（提出後に LINE で必ず知らせる）。
2. Claude が書いた文章
   いったん保留にして LINE に確認コードを送る。本人がそのコードを Claude に伝えたときだけ提出する。
   コードは LINE にしか出さないので、Claude だけでは提出できない。

どちらも、受付期間中で未提出の課題にしか出せない。回数制限と記録（data/submissions.log）付き。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .config import Settings

# 提出できるファイルの種類
FILE_EXTS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".zip",
    ".txt", ".md", ".csv", ".c", ".h", ".cpp", ".hpp", ".py", ".java", ".js", ".html", ".css",
    ".png", ".jpg", ".jpeg",
}
# Claude が書いた文章として受け付ける種類（テキストのみ）
TEXT_EXTS = {".txt", ".md", ".csv", ".c", ".h", ".cpp", ".hpp", ".py", ".java", ".js", ".html", ".css"}
MAX_TEXT_BYTES = 200_000
CODE_TTL_SEC = 30 * 60
MAX_CODE_ATTEMPTS = 5
MAX_SUBMITS_PER_DAY = 10
MAX_PREPARES_PER_HOUR = 10
SETTLE_SEC = 10  # 同期中のファイルを掴まないよう、更新から少し経ったものだけ使う
DONE_DIR_NAME = "提出済み"
_IGNORE = re.compile(r"^(~\$|\.|desktop\.ini$|thumbs\.db$)|\.(tmp|part|crdownload)$", re.I)


class SubmissionError(Exception):
    """提出できない理由（そのまま利用者に見せてよい文）。"""


# ---------------------------------------------------------------- 場所


def inbox_dir(settings: Settings) -> Path:
    p = Path(os.environ.get("SUBMIT_INBOX") or (settings.data_dir / "submit_inbox"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _pending_dir(settings: Settings) -> Path:
    p = settings.data_dir / "submit_pending"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _log_path(settings: Settings) -> Path:
    return settings.data_dir / "submissions.log"


def submit_enabled() -> bool:
    return os.environ.get("SUBMIT_ENABLED", "0").strip().lower() in ("1", "true", "yes")


# ---------------------------------------------------------------- 記録・回数制限


def audit(settings: Settings, action: str, **fields) -> None:
    rec = {"at": datetime.now().isoformat(timespec="seconds"), "action": action, **fields}
    with _log_path(settings).open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _count_recent(settings: Settings, action: str, seconds: int) -> int:
    path = _log_path(settings)
    if not path.exists():
        return 0
    since = datetime.now().timestamp() - seconds
    n = 0
    for line in path.read_text(encoding="utf-8").splitlines()[-500:]:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("action") == action and datetime.fromisoformat(rec["at"]).timestamp() >= since:
            n += 1
    return n


def check_rate(settings: Settings, action: str) -> None:
    if action == "submitted" and _count_recent(settings, "submitting", 86400) >= MAX_SUBMITS_PER_DAY:
        raise SubmissionError(f"提出は1日{MAX_SUBMITS_PER_DAY}件までにしています。明日また試してください。")
    if action == "prepared" and _count_recent(settings, "prepared", 3600) >= MAX_PREPARES_PER_HOUR:
        raise SubmissionError(f"提出の準備は1時間に{MAX_PREPARES_PER_HOUR}件までにしています。")


# ---------------------------------------------------------------- ファイルの検証


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _max_bytes() -> int:
    return int(float(os.environ.get("SUBMIT_MAX_MB", "20")) * 1024 * 1024)


def list_inbox(settings: Settings) -> list[dict]:
    items = []
    for p in sorted(inbox_dir(settings).iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file() or p.is_symlink() or _IGNORE.search(p.name):
            continue
        st = p.stat()
        items.append({
            "file_name": p.name,
            "size_kb": round(st.st_size / 1024, 1),
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="minutes"),
            "allowed": p.suffix.lower() in FILE_EXTS and st.st_size <= _max_bytes(),
        })
    return items


def _same_name(a: str, b: str) -> bool:
    return unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)


def resolve_inbox_file(settings: Settings, file_name: str) -> Path:
    """提出ボックスの中のファイルだけを、名前で安全に取り出す。"""
    if not file_name or any(c in file_name for c in "/\\:") or file_name in (".", ".."):
        raise SubmissionError("ファイル名だけを指定してください（フォルダの指定はできません）。")
    box = inbox_dir(settings).resolve()
    match = next((p for p in box.iterdir() if p.is_file() and _same_name(p.name, file_name)), None)
    if match is None:
        raise SubmissionError(f"提出ボックスに「{file_name}」がありません。list_submission_files で確認してください。")
    if match.is_symlink() or match.resolve().parent != box:
        raise SubmissionError("提出ボックスの外を指すファイルは使えません。")
    validate_file(match)
    if time.time() - match.stat().st_mtime < SETTLE_SEC:
        raise SubmissionError("そのファイルはまだ同期・保存の途中かもしれません。10秒ほど待ってから、もう一度試してください。")
    return match


def validate_file(path: Path) -> None:
    if path.suffix.lower() not in FILE_EXTS:
        raise SubmissionError(f"「{path.suffix}」のファイルは提出できない設定です。")
    size = path.stat().st_size
    if size == 0:
        raise SubmissionError("ファイルが空です。")
    if size > _max_bytes():
        raise SubmissionError(f"ファイルが大きすぎます（上限 {_max_bytes() // (1024 * 1024)}MB）。")


def move_to_done(settings: Settings, path: Path, course: str) -> Path:
    """提出したファイルを「提出済み」に移して、二重に出ないようにする。"""
    done = inbox_dir(settings) / DONE_DIR_NAME
    done.mkdir(exist_ok=True)
    safe_course = re.sub(r'[\\/:*?"<>|]', "_", course)[:30]
    dest = done / f"{datetime.now():%Y%m%d-%H%M}_{safe_course}_{path.name}"
    shutil.move(str(path), dest)
    return dest


# ---------------------------------------------------------------- Claude が書いた文章（確認コード付き）


@dataclass
class Pending:
    id: str
    assignment_key: str
    course: str
    title: str
    file_name: str
    file_path: str
    sha256: str
    size: int
    code_hash: str
    salt: str
    created: float
    expires: float
    attempts: int = 0


def _pending_file(settings: Settings) -> Path:
    return _pending_dir(settings) / "pending.json"


def _load_pending(settings: Settings) -> dict[str, Pending]:
    path = _pending_file(settings)
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    now = time.time()
    items = {k: Pending(**v) for k, v in raw.items()}
    # 期限切れは消す
    for k, p in list(items.items()):
        if p.expires < now:
            shutil.rmtree(Path(p.file_path).parent, ignore_errors=True)
            del items[k]
    return items


def _save_pending(settings: Settings, items: dict[str, Pending]) -> None:
    path = _pending_file(settings)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: asdict(v) for k, v in items.items()}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _hash_code(code: str, salt: str) -> str:
    return hashlib.sha256((salt + code).encode()).hexdigest()


def create_text_pending(settings: Settings, *, assignment_key: str, course: str, title: str,
                        file_name: str, content: str) -> tuple[Pending, str]:
    """Claude が書いた内容を保留にして、(保留, 確認コード) を返す。コードは LINE にだけ送ること。"""
    name = unicodedata.normalize("NFC", file_name.strip())
    if not name or any(c in name for c in '/\\:*?"<>|') or name.startswith("."):
        raise SubmissionError("ファイル名に使えない文字があります。")
    if Path(name).suffix.lower() not in TEXT_EXTS:
        raise SubmissionError(f"Claude が書いた内容として出せるのは {', '.join(sorted(TEXT_EXTS))} だけです。")
    data = content.encode("utf-8")
    if not data.strip():
        raise SubmissionError("内容が空です。")
    if len(data) > MAX_TEXT_BYTES:
        raise SubmissionError(f"内容が長すぎます（上限 {MAX_TEXT_BYTES // 1000}KB）。")

    items = _load_pending(settings)
    pid = secrets.token_hex(4)
    folder = _pending_dir(settings) / pid
    folder.mkdir()
    path = folder / name
    path.write_bytes(data)
    code = f"{secrets.randbelow(10**6):06d}"
    salt = secrets.token_hex(8)
    now = time.time()
    p = Pending(
        id=pid, assignment_key=assignment_key, course=course, title=title, file_name=name,
        file_path=str(path), sha256=file_sha256(path), size=len(data),
        code_hash=_hash_code(code, salt), salt=salt, created=now, expires=now + CODE_TTL_SEC,
    )
    items[pid] = p
    _save_pending(settings, items)
    return p, code


def take_pending(settings: Settings, request_id: str, code: str) -> Pending:
    """確認コードが合えば保留を取り出す（取り出したら一覧から消す）。"""
    items = _load_pending(settings)
    p = items.get(request_id)
    if p is None:
        raise SubmissionError("その提出準備は見つかりません（期限切れの可能性があります）。もう一度準備からやり直してください。")
    if not hmac.compare_digest(_hash_code(code.strip(), p.salt), p.code_hash):
        p.attempts += 1
        if p.attempts >= MAX_CODE_ATTEMPTS:
            del items[request_id]
            shutil.rmtree(Path(p.file_path).parent, ignore_errors=True)
            _save_pending(settings, items)
            raise SubmissionError("確認コードを何度も間違えたので、この提出準備は取り消しました。")
        _save_pending(settings, items)
        raise SubmissionError(f"確認コードが違います（あと{MAX_CODE_ATTEMPTS - p.attempts}回）。")
    path = Path(p.file_path)
    if not path.exists() or file_sha256(path) != p.sha256:
        raise SubmissionError("準備したファイルが変わっているので提出しません。準備からやり直してください。")
    del items[request_id]
    _save_pending(settings, items)
    return p


def discard_pending_files(p: Pending) -> None:
    shutil.rmtree(Path(p.file_path).parent, ignore_errors=True)
