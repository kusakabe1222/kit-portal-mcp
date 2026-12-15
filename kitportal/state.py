"""前回までに見た連絡・通知済みの締切などを JSON ファイルに保存する。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class State:
    seen_messages: list[str] = field(default_factory=list)
    seen_assignments: list[str] = field(default_factory=list)
    deadlines: dict[str, dict] = field(default_factory=dict)  # key -> Deadline.to_dict()
    reminded: list[str] = field(default_factory=list)  # "deadlineKey:threshold"
    login_blocked_at: float | None = None  # ログイン失敗時刻（連続失敗でロックされないよう止める）
    last_error_notice: str | None = None  # エラーを LINE で知らせた日（1日1回まで）
    last_run: str | None = None

    @property
    def first_run(self) -> bool:
        return self.last_run is None


def load_state(path: Path) -> State:
    if not path.exists():
        return State()
    data = json.loads(path.read_text(encoding="utf-8"))
    known = {k: v for k, v in data.items() if k in State.__dataclass_fields__}
    return State(**known)


def save_state(path: Path, state: State) -> None:
    # 古い記録が無限に増えないように切り詰める
    state.seen_messages = state.seen_messages[-2000:]
    state.seen_assignments = state.seen_assignments[-2000:]
    state.reminded = state.reminded[-2000:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # 書き込み途中で落ちても壊れないように置き換え
