import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app_new.platforms.tencent import (
    BrowserTimeoutError, TencentAdapter, _capture_qr_png, _login_engine, _scan_mode_url, _wait_for_login_qr,
)
from app_new.platforms.base import LoginStatus, UserInfo


class ChannelsQrCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_captures_element_without_animations(self):
        page, img = AsyncMock(), AsyncMock()
        img.screenshot.return_value = b"element"
        self.assertEqual(await _capture_qr_png(page, img), b"element")
        img.screenshot.assert_awaited_once_with(type="png", animations="disabled", timeout=5000)
        page.screenshot.assert_not_awaited()

    async def test_timeout_crops_to_the_qr_box(self):
        page, img = AsyncMock(), AsyncMock()
        img.screenshot.side_effect = BrowserTimeoutError("animation")
        box = {"x": 20, "y": 30, "width": 160, "height": 160}
        img.bounding_box.return_value = box
        page.screenshot.return_value = b"crop"
        self.assertEqual(await _capture_qr_png(page, img), b"crop")
        page.screenshot.assert_awaited_once_with(type="png", clip=box, animations="disabled", timeout=5000)

    async def test_timeout_does_not_capture_without_a_qr_box(self):
        page, img = AsyncMock(), AsyncMock()
        img.screenshot.side_effect = BrowserTimeoutError("animation")
        img.bounding_box.return_value = None
        with self.assertRaises(BrowserTimeoutError):
            await _capture_qr_png(page, img)
        page.screenshot.assert_not_awaited()


class ChannelsSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_identity_can_be_read_when_dashboard_hides_finder_id(self):
        page = AsyncMock()
        page.url = 'https://channels.weixin.qq.com/platform'
        response = AsyncMock()
        response.json.return_value = {"ret": 0, "data": {"finderUser": {
            "username": "sph_selected", "nickname": "Selected channel", "headImgUrl": "https://fixture.invalid/avatar"
        }}}
        page.context.request.get.return_value = response
        result = await TencentAdapter()._extract_user_info(page, [])
        self.assertEqual(result.user_id, 'sph_selected')
        self.assertEqual(result.name, 'Selected channel')
        page.goto.assert_not_awaited()
        page.query_selector.assert_not_awaited()

    async def test_scan_cookie_waits_for_account_selection_without_navigation(self):
        adapter = TencentAdapter()
        adapter._extract_user_info = AsyncMock(return_value=UserInfo())
        page, context = AsyncMock(), AsyncMock()
        context.cookies.return_value = [{"name": "wxuin", "value": "123"}]
        session = {"page": page, "context": context, "login_scan_reported": True}
        with patch('app_new.platforms.tencent.tencent_session_manager.get_session', return_value=session):
            result = await adapter.poll_status('fixture')
        self.assertEqual(result.status, LoginStatus.SCANNED)
        self.assertIn('读取视频号', result.message)
        page.goto.assert_not_awaited()
        context.storage_state.assert_not_awaited()

    async def test_selected_account_uses_fresh_cookies_and_defers_browser_cleanup(self):
        adapter = TencentAdapter()
        adapter._extract_user_info = AsyncMock(return_value=UserInfo(user_id='sph_fixture', name='Selected'))
        adapter.cleanup_session = AsyncMock()
        page, context = AsyncMock(), AsyncMock()
        context.cookies.side_effect = [[{"name": "wxuin", "value": "123"}], [{"name": "session_key", "value": "selected-fixture"}]]
        context.storage_state.return_value = {"cookies": [{"name": "session_key", "value": "selected-fixture"}]}
        session = {"page": page, "context": context, "login_scan_reported": True}
        with patch('app_new.platforms.tencent.tencent_session_manager.get_session', return_value=session):
            result = await adapter.poll_status('fixture')
        self.assertEqual(result.status, LoginStatus.CONFIRMED)
        self.assertEqual(result.cookies, {"session_key": "selected-fixture"})
        adapter.cleanup_session.assert_not_awaited()
        page.goto.assert_not_awaited()

    async def test_extraction_does_not_wait_for_hidden_id_or_use_wechat_uin(self):
        adapter = TencentAdapter()
        page = AsyncMock()
        page.url = 'https://channels.weixin.qq.com/platform'
        page.query_selector.return_value = None
        page.evaluate.return_value = None
        with patch('app_new.platforms.tencent.asyncio.sleep', AsyncMock()):
            result = await asyncio.wait_for(adapter._extract_user_info(page, [{"name": "wxuin", "value": "123"}]), 1)
        self.assertFalse(result.user_id)
        page.wait_for_selector.assert_not_awaited()


class ChannelsQrLoadingTests(unittest.IsolatedAsyncioTestCase):
    def test_scan_mode_keeps_oauth_parameters_and_only_updates_the_official_widget(self):
        official = "https://open.weixin.qq.com/connect/qrconnect?state=a%2Bb&redirect_uri=https%3A%2F%2Fexample.invalid"
        self.assertEqual(_scan_mode_url(official), official + "&fast_login=0")
        self.assertEqual(_scan_mode_url(official + "&fast_login=1"), official + "&fast_login=0")
        for url in (
            "https://example.invalid/connect/qrconnect?fast_login=1",
            "https://open.weixin.qq.com/connect/related?fast_login=1",
            "http://open.weixin.qq.com/connect/qrconnect?fast_login=1",
        ):
            self.assertEqual(_scan_mode_url(url), url)

    async def test_uses_available_project_firefox_on_macos(self):
        with (
            patch("app_new.platforms.tencent.sys.platform", "darwin"),
            patch("app_new.platforms.tencent.project_browsers.default_executable", return_value={"kind": "firefox"}),
        ):
            self.assertEqual(_login_engine(), "firefox")
        with (
            patch("app_new.platforms.tencent.sys.platform", "darwin"),
            patch("app_new.platforms.tencent.project_browsers.default_executable", return_value=None),
        ):
            self.assertEqual(_login_engine(), "chromium")

    async def test_retries_visible_wechat_error_then_shows_a_loaded_image(self):
        retry = AsyncMock()
        retry.is_visible.return_value = True
        page = SimpleNamespace(get_by_text=lambda *a, **kw: SimpleNamespace(first=retry))
        image = object()
        with (
            patch("app_new.platforms.tencent._QR_INITIAL_GRACE_SECONDS", 0),
            patch("app_new.platforms.tencent._QR_POLL_SECONDS", 0),
            patch("app_new.platforms.tencent._visible_login_qr", AsyncMock(side_effect=[None, image])),
        ):
            self.assertIs(await _wait_for_login_qr(page), image)
        retry.click.assert_awaited_once()

    async def test_limit_retries_when_official_login_keeps_failing(self):
        retry = AsyncMock()
        retry.is_visible.return_value = True
        page = SimpleNamespace(get_by_text=lambda *a, **kw: SimpleNamespace(first=retry))
        with (
            patch("app_new.platforms.tencent._QR_INITIAL_GRACE_SECONDS", 0),
            patch("app_new.platforms.tencent._QR_RETRY_DELAY_SECONDS", 0),
            patch("app_new.platforms.tencent._QR_POLL_SECONDS", 0),
            patch("app_new.platforms.tencent._visible_login_qr", AsyncMock(return_value=None)),
            self.assertRaisesRegex(RuntimeError, "加载失败"),
        ):
            await _wait_for_login_qr(page)
        self.assertEqual(retry.click.await_count, 2)

    async def test_timeout_closes_browser_and_driver_without_registering_login(self):
        page = AsyncMock()
        page.goto.return_value = None
        context = AsyncMock()
        context.new_page.return_value = page
        driver = SimpleNamespace(stop=AsyncMock())
        browser = SimpleNamespace(close=AsyncMock())

        async def no_image(_page):
            await asyncio.sleep(60)

        with (
            patch("app_new.platforms.tencent._QR_TIMEOUT_SECONDS", 0.03),
            patch("app_new.platforms.tencent.async_playwright", return_value=SimpleNamespace(start=AsyncMock(return_value=driver))),
            patch("app_new.platforms.tencent.create_context_with_policy", AsyncMock(return_value=(browser, context, None, {}))),
            patch("app_new.platforms.tencent._login_engine", return_value="firefox"),
            patch("app_new.platforms.tencent._wait_for_login_qr", side_effect=no_image),
            patch("app_new.platforms.tencent.tencent_session_manager.create_session") as create,
            self.assertRaisesRegex(RuntimeError, "等待微信显示二维码超时"),
        ):
            await TencentAdapter().get_qrcode()
        create.assert_not_called()
        browser.close.assert_awaited_once()
        driver.stop.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
