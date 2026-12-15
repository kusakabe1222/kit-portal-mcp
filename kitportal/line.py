"""LINE Messaging API でプッシュメッセージを送る。

無料のコミュニケーションプランは月200通まで。1回の実行でまとめて1通にする。
"""

from __future__ import annotations

import logging
import os
import time
import uuid

import requests

log = logging.getLogger(__name__)

PUSH_URL = os.environ.get("LINE_PUSH_URL", "https://api.line.me/v2/bot/message/push")
MAX_TEXT = 5000  # LINE のテキストメッセージの上限


class LineError(Exception):
    pass


def push_text(token: str, user_id: str, text: str, retries: int = 2) -> None:
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 20] + "\n…（長いので省略）"
    retry_key = str(uuid.uuid4())  # 再送しても二重に届かないようにする
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Line-Retry-Key": retry_key,
    }
    body = {"to": user_id, "messages": [{"type": "text", "text": text}]}

    for attempt in range(retries + 1):
        try:
            r = requests.post(PUSH_URL, headers=headers, json=body, timeout=15)
        except requests.RequestException as e:
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise LineError(f"LINE に接続できませんでした: {e}") from e

        if r.status_code == 200:
            log.info("LINE に送信しました（%d文字）", len(text))
            return
        if r.status_code == 409:  # 同じ retry key で送信済み
            log.info("LINE: 送信済み（409）")
            return
        if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code == 429:
            raise LineError("LINE の送信上限に達しました（無料プランは月200通）")
        raise LineError(f"LINE 送信エラー {r.status_code}: {r.text[:300]}")
