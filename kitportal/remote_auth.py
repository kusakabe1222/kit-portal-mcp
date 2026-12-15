"""リモート MCP（claude.ai / Claude Duet のカスタムコネクタ）の本人確認と記録。

- Google アカウントでのログイン（OAuth）を必須にする
- ログインできても、ALLOWED_EMAILS に書いたメールアドレス以外は何もできない
- 受け付ける OAuth の戻り先は Claude のものだけ
- ツールが呼ばれるたびに、誰が何を呼んだかを記録する
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("kitportal.remote")

# Claude（claude.ai / Claude Duet）の OAuth の戻り先
CLAUDE_CALLBACKS = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
]
GOOGLE_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]


def email_of(token) -> str | None:
    """アクセストークンから確認済みのメールアドレスを取り出す（未確認なら None）。"""
    if token is None:
        return None
    claims = getattr(token, "claims", None) or {}
    email = str(claims.get("email") or "").strip().lower()
    verified = claims.get("email_verified") in (True, "true", "True", 1)
    return email if email and verified else None


def make_allow_check(allowed_emails: set[str]):
    allowed = {e.strip().lower() for e in allowed_emails if e.strip()}

    def only_allowed(ctx) -> bool:
        email = email_of(getattr(ctx, "token", None))
        ok = email is not None and email in allowed
        if not ok:
            log.warning("許可されていない利用者を拒否しました: %s", email or "(メール不明)")
        return ok

    return only_allowed


def setup_google_auth(
    mcp,
    *,
    client_id: str,
    client_secret: str,
    public_url: str,
    allowed_emails: set[str],
    state_dir: Path,
) -> None:
    """mcp に Google ログインと許可リストのチェックを付ける。"""
    import fastmcp
    from fastmcp.server.auth.providers.google import GoogleProvider
    from fastmcp.server.middleware import AuthMiddleware

    if not allowed_emails:
        raise ValueError("ALLOWED_EMAILS が空です")

    # OAuth の登録情報（暗号化して保存）を data/ の下に置き、再起動しても消えないようにする
    state_dir.mkdir(parents=True, exist_ok=True)
    fastmcp.settings.home = state_dir

    mcp.auth = GoogleProvider(
        client_id=client_id,
        client_secret=client_secret,
        base_url=public_url.rstrip("/"),
        required_scopes=GOOGLE_SCOPES,
        allowed_client_redirect_uris=CLAUDE_CALLBACKS,
        require_authorization_consent=True,
    )
    mcp.add_middleware(AuthMiddleware(auth=make_allow_check(allowed_emails)))
    mcp.add_middleware(_audit_middleware())


def _audit_middleware():
    from fastmcp.server.dependencies import get_access_token
    from fastmcp.server.middleware import Middleware

    class AuditMiddleware(Middleware):
        """ツールが呼ばれるたびに、誰が何を呼んだかをログに残す。"""

        async def on_call_tool(self, context, call_next):
            name = getattr(context.message, "name", "?")
            who = email_of(get_access_token()) or "(不明)"
            log.info("ツール呼び出し: %s（%s）", name, who)
            return await call_next(context)

    return AuditMiddleware()
