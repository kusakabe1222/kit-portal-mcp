"""ヘッドレスブラウザ（Playwright + Chromium）でポータルにログインして画面を取得する。

ポータルの一覧は JavaScript で描画されるため、requests ではなく実ブラウザを使う。
1回の実行で「ログイン → 必要な画面を取得 → ログアウト → ブラウザ終了」を行い、
常駐はしない（常時起動マシンのメモリを食わないように）。
"""

from __future__ import annotations

import logging
import re
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from playwright.sync_api import Page, TimeoutError as PWTimeout, sync_playwright

from .config import Settings
from .parsers import LayoutChanged

log = logging.getLogger(__name__)

# 画像・フォント・動画は読み込まない（通信量と CPU を節約）
_BLOCK_TYPES = {"image", "font", "media"}


class LoginError(Exception):
    """学籍番号・パスワードが通らなかった。"""


_TITLE_PREFIX_RE = re.compile(r"^(?:【[^】]{1,20}】[：:]\s*)+")


def same_title_key(text: str) -> str:
    """課題名を比べるための形にする（先頭の「【レポート課題】：」、全角半角、空白の違いを無視）。"""
    s = unicodedata.normalize("NFKC", text or "").strip()
    s = _TITLE_PREFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


class PortalSession:
    """ログイン済みのページを操作するための薄いラッパー。"""

    def __init__(self, page: Page, settings: Settings):
        self.page = page
        self.settings = settings
        # ページが出す確認ダイアログ（confirm/alert）は、最後の提出のときだけ「OK」にする
        self.accept_dialogs = False
        self.dialog_messages: list[str] = []
        page.on("dialog", self._on_dialog)

    def _on_dialog(self, dialog) -> None:
        self.dialog_messages.append(dialog.message)
        log.info("ページのダイアログ: %s（%s）", dialog.message, "OK" if self.accept_dialogs else "キャンセル")
        try:
            dialog.accept() if self.accept_dialogs else dialog.dismiss()
        except Exception:  # noqa: BLE001
            pass

    def _settle(self, timeout_ms: int = 15000) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=timeout_ms)
        except PWTimeout:
            log.debug("networkidle を待ちきれなかったので続行")

    def top_html(self) -> str:
        """トップページ（メッセージ・予定・共通告知）の HTML。"""
        if "/top" not in self.page.url and "KITP0010001" not in self.page.url:
            self.page.goto(self.settings.top_url, wait_until="domcontentloaded")
        # 一覧は JavaScript で後から描画されるので、行が出るまで待つ
        try:
            self.page.wait_for_selector("#Kitpc0200ListPC tr", state="attached", timeout=20000)
        except PWTimeout as e:
            if self.page.locator("#Kitpc0200ListPC").count() == 0:
                raise LayoutChanged("トップページのメッセージ一覧が表示されませんでした") from e
            log.info("メッセージ一覧が空でした")
        self._settle()
        return self.page.content()

    def assignments_html(self) -> str:
        """KITナビの「課題状況照会」（eシラバスのダッシュボード）を開き、全件表示にした HTML。

        ボタンと同じく、ログイン済みのポータル画面から空のフォームを POST して開く。
        """
        if self.page.locator("#logoutForm").count() == 0:
            self.page.goto(self.settings.top_url, wait_until="domcontentloaded")
        with self.page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
            self.page.evaluate(
                """(url) => {
                    const f = document.createElement('form');
                    f.method = 'post'; f.action = url; f.target = '_self';
                    document.body.appendChild(f); f.submit();
                }""",
                self.settings.dashboard_url,
            )
        try:
            self.page.wait_for_selector("#DTDashboardMyList", state="attached", timeout=30000)
        except PWTimeout as e:
            raise LayoutChanged("課題状況照会の一覧が表示されませんでした") from e
        self._settle()
        # 10件ずつのページ送りを解除して、全件を表に出す
        shown_all = self.page.evaluate(
            """() => {
                const $ = window.jQuery;
                if ($ && $.fn && $.fn.dataTable && $.fn.dataTable.isDataTable('#DTDashboardMyList')) {
                    $('#DTDashboardMyList').DataTable().page.len(-1).draw(false);
                    return true;
                }
                return false;
            }"""
        )
        if not shown_all:
            log.info("課題一覧の全件表示に切り替えられませんでした（表示中の分だけ読みます）")
        return self.page.content()

    # ------------------------------------------------------------ レポート提出（eシラバス）

    def open_course(self, open_year: str, risyu_code: str) -> None:
        """課題状況照会の「照会」と同じく、科目の eシラバスを（同じタブで）開く。"""
        if self.page.locator("#DashboardMyList_Open").count() == 0:
            self.assignments_html()
        with self.page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
            self.page.evaluate(
                """([y, r]) => {
                    const f = document.getElementById('DashboardMyList_Open');
                    f.querySelector('[name=OPEN_YEAR]').value = y;
                    f.querySelector('[name=RISYU_CODE]').value = r;
                    f.target = '_self';
                    f.submit();
                }""",
                [open_year, risyu_code],
            )
        self._settle()

    def _dialog_buttons(self):
        return [b for b in self.page.locator("#ReportSummary button").all() if b.is_visible()]

    def _click_dialog_button(self, text: str) -> None:
        for b in self._dialog_buttons():
            if b.inner_text().strip() == text:
                b.click()
                return
        names = [b.inner_text().strip() for b in self._dialog_buttons()]
        raise LayoutChanged(f"「{text}」ボタンが見つかりません（あるボタン: {names}）")

    def open_report_dialog(self, title: str) -> str:
        """eシラバスで「【レポート課題】：<課題名>」のリンクを押し、「レポート提出」画面を開く。

        課題名そのものに「【レポート課題】：」が付いている課題（例: レポート5再提出）もあるので、
        先頭の「【…】：」と空白の違いを無視して比べる。
        """
        want = same_title_key(title)
        links = [a for a in self.page.locator("a[href*='execReport']").all() if same_title_key(a.inner_text()) == want]
        if len(links) != 1:
            raise LayoutChanged(f"eシラバスに「{title}」のリンクが {len(links)} 個あります（1個のはず）")
        links[0].click()
        try:
            self.page.wait_for_selector("#ReportSummary button:has-text('レポート登録')", timeout=20000)
        except PWTimeout as e:
            raise LayoutChanged("「レポート提出」画面が開きませんでした") from e
        return self.page.inner_html("#ReportSummary")

    def open_report_entry(self) -> str:
        """「レポート登録」を押して、ファイルを選ぶ画面にする（まだ何も送らない）。"""
        self._click_dialog_button("レポート登録")
        try:
            self.page.wait_for_selector("#ReportSummary form#ReportEntry", timeout=20000)
        except PWTimeout as e:
            raise LayoutChanged("レポート登録の画面になりませんでした") from e
        return self.page.inner_html("#ReportSummary")

    def attach_and_confirm(self, file_path: Path) -> str:
        """ファイルを添付して「登録確認」を押し、確認画面の HTML を返す（まだ提出はしない）。"""
        self.page.locator("#ReportEntry input[name='FILE_MODE.1'][value='add']").check()
        self.page.wait_for_function(
            "() => { const i = document.querySelector(\"#ReportEntry input[name='FILE_DATA.1']\");"
            " return !!i && !i.disabled; }",
            timeout=10000,
        )
        self.page.locator("#ReportEntry input[name='FILE_DATA.1']").set_input_files(str(file_path))
        before = len(self.dialog_messages)
        self._click_dialog_button("登録確認")
        try:
            self.page.wait_for_function("() => !document.querySelector('#ReportSummary form#ReportEntry')", timeout=60000)
        except PWTimeout as e:
            msgs = self.dialog_messages[before:]
            raise LayoutChanged(f"登録確認の画面に進めませんでした{('（' + ' / '.join(msgs) + '）') if msgs else ''}") from e
        self._settle()
        return self.page.inner_html("#ReportSummary")

    FINAL_BUTTON_TEXTS = ("登録", "提出", "登録する", "提出する")

    def final_button_names(self) -> list[str]:
        return [b.inner_text().strip() for b in self._dialog_buttons()]

    def press_final(self) -> None:
        """確認画面の最後のボタン（「登録」など）を押す。押したら取り消せない。"""
        buttons = self._dialog_buttons()
        finals = [b for b in buttons if b.inner_text().strip() in self.FINAL_BUTTON_TEXTS]
        # 実物の確認画面は、上と下に同じボタン（「登録」「戻る」）が並ぶ。
        # 同じ名前のボタンが複数あるのはよいが、「登録」と「提出」のように違う名前が混ざっていたら止める。
        labels = {b.inner_text().strip() for b in finals}
        if len(labels) != 1:
            raise LayoutChanged(f"最後の提出ボタンを1つに決められませんでした（あるボタン: {self.final_button_names()}）")
        self.accept_dialogs = True
        try:
            finals[0].click()
            self.page.wait_for_timeout(1500)
            self._settle(30000)
        finally:
            self.accept_dialogs = False

    def screenshot(self, path: Path) -> None:
        self.page.screenshot(path=str(path), full_page=True)


def _login(page: Page, settings: Settings) -> None:
    page.goto(settings.login_url, wait_until="load")
    form = 'form[name="loginform"]'
    try:
        page.wait_for_selector(f'{form} input[name="uid"]', timeout=20000)
    except PWTimeout as e:
        raise LayoutChanged("ログイン画面の入力欄が見つかりません") from e
    # ボタンの処理は require.js で後から読み込まれるので、読み込みが落ち着くまで待つ
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except PWTimeout:
        pass

    # 処理が付く前に押すと何も送信されない。送信されたことを確かめ、されていなければ押し直す。
    # （送信されていない押し直しは、パスワード間違いの回数には数えられない）
    sent = False
    for attempt in range(4):
        page.fill(f'{form} input[name="uid"]', settings.kit_id)
        page.fill(f'{form} input[name="pw"]', settings.kit_password)
        try:
            with page.expect_request(
                lambda r: r.method == "POST" and "Login" in r.url, timeout=6000
            ):
                page.click("#StudentLoginBtn")
            sent = True
            break
        except PWTimeout:
            log.info("ログインボタンがまだ反応しないので、少し待って押し直します（%d回目）", attempt + 1)
            page.wait_for_timeout(2000)
    if not sent:
        raise LayoutChanged("ログインボタンを押しても送信されませんでした")

    try:
        page.wait_for_function(
            "() => !document.querySelector('form[name=\"loginform\"]')"
            " && !!document.querySelector('#KITPC0200')",
            timeout=30000,
        )
    except PWTimeout as e:
        if page.locator(f'{form} input[name="pw"]').count() > 0:
            raise LoginError("ログインできませんでした。学籍番号とパスワードを確認してください。") from e
        raise LayoutChanged("ログイン後の画面が想定と違います") from e
    log.info("ログイン成功")


def _logout(page: Page, settings: Settings) -> None:
    try:
        if page.locator("#logoutForm").count() == 0:
            # 課題状況照会など別システムの画面にいるときは、ポータルに戻ってからログアウト
            page.goto(settings.top_url, wait_until="domcontentloaded", timeout=15000)
            if page.locator("#logoutForm").count() == 0:
                return
        with page.expect_navigation(wait_until="domcontentloaded", timeout=10000):
            page.evaluate("() => document.getElementById('logoutForm').submit()")
        log.info("ログアウトしました")
    except Exception:  # noqa: BLE001 - ログアウト失敗は致命的ではない
        log.debug("ログアウトに失敗（無視）", exc_info=True)


@contextmanager
def portal_session(settings: Settings) -> Iterator[PortalSession]:
    """with portal_session(settings) as s: でログイン済みセッションを得る。"""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=settings.headless,
            executable_path=settings.chromium_path,
            args=["--disable-dev-shm-usage", "--no-first-run", "--disable-extensions"],
        )
        context = browser.new_context(
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            viewport={"width": 1280, "height": 900},
        )
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in _BLOCK_TYPES
            else route.continue_(),
        )
        page = context.new_page()
        page.set_default_timeout(30000)
        logged_in = False
        try:
            _login(page, settings)
            logged_in = True
            yield PortalSession(page, settings)
        except Exception:
            _save_debug(page, settings.data_dir)
            raise
        finally:
            if logged_in:
                _logout(page, settings)
            context.close()
            browser.close()


def _save_debug(page: Page, data_dir: Path, keep: int = 3) -> None:
    """失敗時の画面を data/debug に残す（直近 keep 件だけ保持）。"""
    try:
        debug_dir = data_dir / "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        # 念のためパスワード欄を空にしてから保存する
        page.evaluate(
            "() => document.querySelectorAll('input[type=password], input[name=password], input[name=pw]')"
            ".forEach(e => { e.value = ''; e.removeAttribute('value'); })"
        )
        (debug_dir / f"error-{stamp}.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(debug_dir / f"error-{stamp}.png"), full_page=True)
        files = sorted(debug_dir.glob("error-*"))
        for old in files[: max(0, len(files) - keep * 2)]:
            old.unlink(missing_ok=True)
        log.info("失敗時の画面を %s に保存しました", debug_dir)
    except Exception:  # noqa: BLE001
        log.debug("デバッグ保存に失敗", exc_info=True)
