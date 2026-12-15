"""設定の読み込み（.env と環境変数）。

パスワードなどの秘密情報はコードに書かず、プロジェクト直下の .env に置く。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

DEFAULT_PORTAL_BASE = "https://navi.mars.kanazawa-it.ac.jp/portal/student"
# KITナビの「課題状況照会」ボタンの送信先（eシラバスのダッシュボード）
DEFAULT_DASHBOARD_URL = "https://mars41.mars.kanazawa-it.ac.jp/eSylla/DashboardPortalAuth"


class ConfigError(Exception):
    """設定が足りない・おかしいときのエラー。"""


def _split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass
class Settings:
    kit_id: str
    kit_password: str
    line_token: str | None = None
    line_user_id: str | None = None
    portal_base: str = DEFAULT_PORTAL_BASE
    dashboard_url: str = DEFAULT_DASHBOARD_URL
    data_dir: Path = field(default_factory=lambda: BASE_DIR / "data")
    chromium_path: str | None = None
    headless: bool = True
    remind_days: list[int] = field(default_factory=lambda: [3, 1, 0])
    mute_senders: list[str] = field(default_factory=list)
    cache_minutes: int = 10
    # tomorrow: 明日締切の未提出課題だけを1日1回送る / full: 新着・3日前・当日夜なども送る
    notify_mode: str = "tomorrow"
    # 締切が学期末になっている毎週の個人課題（PD など）は、受付開始から N 日後を締切の目安にする
    weekly_courses: list[str] = field(default_factory=lambda: ["プロジェクトデザイン"])
    weekly_due_days: int = 7

    @property
    def login_url(self) -> str:
        return self.portal_base

    @property
    def top_url(self) -> str:
        return self.portal_base.rstrip("/") + "/top"

    @property
    def line_enabled(self) -> bool:
        return bool(self.line_token and self.line_user_id)


def load_settings(require_line: bool = False) -> Settings:
    """.env を読み込んで Settings を作る。"""
    load_dotenv(ENV_FILE)

    kit_id = os.environ.get("KIT_ID", "").strip()
    kit_password = os.environ.get("KIT_PASSWORD", "")
    if not kit_id or not kit_password:
        raise ConfigError(
            f"KIT_ID と KIT_PASSWORD が設定されていません。{ENV_FILE} を作成してください"
            "（.env.example をコピーして編集）。"
        )

    data_dir = Path(os.environ.get("DATA_DIR") or (BASE_DIR / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)

    try:
        remind_days = sorted(
            {int(x) for x in _split_list(os.environ.get("REMIND_DAYS", "3,1,0"))},
            reverse=True,
        )
    except ValueError as e:
        raise ConfigError("REMIND_DAYS は 3,1,0 のように数字をカンマ区切りで書いてください") from e

    try:
        weekly_due_days = int(os.environ.get("WEEKLY_DUE_DAYS", "7"))
    except ValueError as e:
        raise ConfigError("WEEKLY_DUE_DAYS は 7 のように数字で書いてください（0 で無効）") from e

    settings = Settings(
        kit_id=kit_id,
        kit_password=kit_password,
        line_token=os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") or None,
        line_user_id=os.environ.get("LINE_USER_ID") or None,
        portal_base=os.environ.get("KIT_PORTAL_BASE", DEFAULT_PORTAL_BASE),
        dashboard_url=os.environ.get("KIT_DASHBOARD_URL", DEFAULT_DASHBOARD_URL),
        data_dir=data_dir,
        chromium_path=os.environ.get("CHROMIUM_PATH") or None,
        headless=os.environ.get("HEADLESS", "1") not in ("0", "false", "False"),
        remind_days=remind_days,
        mute_senders=_split_list(os.environ.get("MUTE_SENDERS")),
        cache_minutes=int(os.environ.get("CACHE_MINUTES", "10")),
        notify_mode=(os.environ.get("NOTIFY_MODE") or "tomorrow").strip().lower(),
        weekly_courses=_split_list(os.environ.get("WEEKLY_COURSES", "プロジェクトデザイン")),
        weekly_due_days=weekly_due_days,
    )
    if settings.notify_mode not in ("tomorrow", "full"):
        raise ConfigError("NOTIFY_MODE は tomorrow か full を指定してください")

    if require_line and not settings.line_enabled:
        raise ConfigError(
            "LINE_CHANNEL_ACCESS_TOKEN と LINE_USER_ID が設定されていません（README の LINE 設定を参照）。"
        )
    return settings
