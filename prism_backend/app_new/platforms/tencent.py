"""
Tencent (Weixin Channels) Platform Adapter - 视频号平台适配器

Playwright扫码实现。
✅ 这是视频号扫码登录的**生产实现**（worker.py 的 PLATFORM_ADAPTERS 指向本文件）。

历史来源: fastapi_app/api/v1/auth/services.py::TencentLoginService
  —— 那份旧实现已标注为死代码，不参与任何实际链路，请勿再去修改它。
"""
import asyncio
import base64
import re
import sys
import uuid
from contextlib import suppress
from typing import Dict, Any
from urllib.parse import urlsplit, urlunsplit

from loguru import logger
from utils.automation_provider import async_playwright, Page, TimeoutError as BrowserTimeoutError
from myUtils.automation_context_factory import create_context_with_policy
from tools import project_browsers

from .base import PlatformAdapter, QRCodeData, UserInfo, LoginResult, LoginStatus, risk_control_detected, scan_confirmation_visible
from ..session_manager import tencent_session_manager


_LOGIN_URL = "https://channels.weixin.qq.com/"
_DIRECT_LOGIN_URL = "https://channels.weixin.qq.com/login.html"
_QR_ROUTE = "https://open.weixin.qq.com/connect/qrconnect**"
_QR_SELECTOR = "img.js_qrcode_img.web_qrcode_img"
_QR_TIMEOUT_SECONDS = 36
_QR_MAX_RETRIES = 2
_QR_INITIAL_GRACE_SECONDS = 1.5
_QR_RETRY_DELAY_SECONDS = 5
_QR_POLL_SECONDS = 0.4


class _QrPageUnavailable(RuntimeError):
    pass


async def _capture_qr_png(page, img) -> bytes:
    """Capture the located QR code without waiting on the iframe reveal animation."""
    try:
        return await img.screenshot(type="png", animations="disabled", timeout=5000)
    except BrowserTimeoutError:
        box = await img.bounding_box(timeout=5000)
        if not box or box["width"] <= 0 or box["height"] <= 0 or box["x"] < 0 or box["y"] < 0:
            raise
        return await page.screenshot(type="png", clip=box, animations="disabled", timeout=5000)


async def _visible_login_qr(page):
    for frame in page.frames:
        source = urlsplit(frame.url)
        if source.scheme != "https" or source.hostname != "open.weixin.qq.com" or source.path != "/connect/qrconnect":
            continue
        candidates = frame.locator(_QR_SELECTOR)
        for index in range(await candidates.count()):
            img = candidates.nth(index)
            if await img.is_visible() and await img.evaluate("(img) => img.complete && img.naturalWidth > 0", timeout=1500):
                return img
    return None


async def _wait_for_login_qr(page):
    loop = asyncio.get_running_loop()
    next_retry_at = loop.time() + _QR_INITIAL_GRACE_SECONDS
    retries = 0
    while True:
        # The parent's retry message can appear while the child frame is still loading.
        # Give each retry time to settle, and stop if the page keeps reporting failure.
        try:
            img = await _visible_login_qr(page)
            if img is not None:
                return img
        except BrowserTimeoutError:
            pass

        retry = page.get_by_text("加载失败，点击重试", exact=True).first
        if await retry.is_visible() and loop.time() >= next_retry_at:
            if retries >= _QR_MAX_RETRIES:
                raise _QrPageUnavailable("微信视频号登录页仍提示加载失败。请稍后重新获取二维码。")
            retries += 1
            with suppress(BrowserTimeoutError):
                await retry.click(timeout=1500)
            next_retry_at = loop.time() + _QR_RETRY_DELAY_SECONDS
        await asyncio.sleep(_QR_POLL_SECONDS)


def _scan_mode_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "open.weixin.qq.com" or parts.path != "/connect/qrconnect":
        return url
    # The official WxLogin SDK uses this widget option for a scan-only flow.
    # Preserve every other query field, including the original OAuth state.
    query, found = re.subn(r"(^|&)fast_login=[^&]*", r"\1fast_login=0", parts.query)
    if not found:
        query += ("&" if query else "") + "fast_login=0"
    return urlunsplit(parts._replace(query=query))


async def _select_scan_mode(route) -> None:
    request = route.request
    if request.is_navigation_request():
        scan_url = _scan_mode_url(request.url)
        if scan_url != request.url:
            await route.continue_(url=scan_url)
            return
    await route.continue_()


async def load_channels_login_qr(page) -> str:
    """Show and capture a fresh, visible QR from the official login page."""
    await page.route(_QR_ROUTE, _select_scan_mode)
    try:
        return await _capture_channels_login(page)
    finally:
        with suppress(Exception):
            async with asyncio.timeout(1):
                await page.unroute(_QR_ROUTE, _select_scan_mode)


async def _capture_channels_login(page) -> str:
    for url in (_LOGIN_URL, _DIRECT_LOGIN_URL):
        stage = "打开微信视频号登录页"
        try:
            try:
                response = await page.goto(url, timeout=12000, wait_until="commit")
                if response and response.status >= 400:
                    raise RuntimeError(f"微信视频号登录页暂时不可用（HTTP {response.status}）。")
            except Exception as exc:
                # The official landing page can interrupt its first navigation by redirecting.
                if "ERR_ABORTED" not in str(exc):
                    raise
            stage = "等待微信显示二维码"
            img = await _wait_for_login_qr(page)
            stage = "读取微信二维码"
            png = await _capture_qr_png(page, img)
            return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        except BrowserTimeoutError as exc:
            raise RuntimeError(f"{stage}超时。请稍后重新获取二维码。") from exc
        except _QrPageUnavailable:
            if url == _DIRECT_LOGIN_URL:
                raise
            # The official home page usually redirects here. Open the login
            # page afresh once when the previous initialisation failed.
    raise AssertionError("微信视频号没有可用的登录入口")


async def _close_login_runtime(browser, playwright) -> None:
    # Stop the driver even if closing Chromium itself fails.
    for close in (getattr(browser, "close", None), getattr(playwright, "stop", None)):
        if close is not None:
            with suppress(Exception):
                async with asyncio.timeout(2):
                    await close()


def _login_engine() -> str:
    # On macOS the official page's desktop-WeChat quick login can stall in
    # Chromium. The project Firefox renders the same site's QR flow normally.
    if sys.platform == "darwin" and project_browsers.default_executable("firefox"):
        return "firefox"
    return "chromium"


class TencentAdapter(PlatformAdapter):
    """视频号登录适配器 (Playwright扫码)"""

    def __init__(self, config: Dict[str, Any] = None):
        super().__init__(config)
        self.platform_name = "tencent"  # channels
        self.headless = config.get("headless", True) if config else True
        self.account_id = config.get("account_id") if config else None

    async def get_qrcode(self) -> QRCodeData:
        """
        生成视频号登录二维码

        访问: https://channels.weixin.qq.com
        提取二维码图片 (在iframe中)
        """
        session_id = str(uuid.uuid4())

        playwright = browser = None
        registered = False
        stage = "启动视频号登录浏览器"
        try:
            async with asyncio.timeout(_QR_TIMEOUT_SECONDS):
                playwright = await async_playwright().start()
                browser, context, _, _ = await create_context_with_policy(
                    playwright,
                    platform=self.platform_name,
                    account_id=None,
                    headless=self.headless,
                    force_ephemeral=True,
                    disable_proxy=True,
                    base_context_opts={"viewport": {"width": 1280, "height": 800}},
                    engine_override=_login_engine(),
                )
                page = await context.new_page()
                stage = "等待微信显示二维码"
                qr_image = await load_channels_login_qr(page)

            tencent_session_manager.create_session(session_id, {
                "playwright": playwright,
                "browser": browser,
                "context": context,
                "page": page
            })
            registered = True
            return QRCodeData(
                session_id=session_id,
                qr_url=_LOGIN_URL,
                qr_image=qr_image,
                expires_in=300,
            )
        except (TimeoutError, BrowserTimeoutError) as exc:
            raise RuntimeError(f"{stage}超时。请稍后重新获取二维码。") from exc
        finally:
            if not registered:
                await _close_login_runtime(browser, playwright)

    async def poll_status(self, session_id: str) -> LoginResult:
        """
        轮询视频号登录状态

        判断标准:
        - 关键Cookie存在 (session_key, ticket, wxuin, uin, finder_username等)
        """
        # ✅ 使用 SessionManager 获取会话（内存优先，Redis 兜底）
        session = tencent_session_manager.get_session(session_id)
        if not session:
            return LoginResult(status=LoginStatus.EXPIRED, message="Session expired")

        page = session["page"]
        context = session["context"]

        try:
            from .tencent_selection import account_choices
            choices = await account_choices(page)
            if choices:
                session['login_scan_reported'] = True
                return LoginResult(status=LoginStatus.RISK_CONTROL, message="请选择要登录的视频号",
                                   verification={"stage": "account_selection", "accounts": choices})
            cookies_list = await context.cookies()

            # 检查关键Cookie
            if any(c["name"] in ["session_key", "ticket", "ticket_id", "wxuin", "uin", "finder_username"] for c in cookies_list):
                if not session.get("login_scan_reported"):
                    session["login_scan_reported"] = True
                    return LoginResult(status=LoginStatus.SCANNED, message="已扫码，正在同步账号")
                # Scan cookies identify the WeChat session, not the selected
                # Channels account. Keep the user's selection page intact.
                user_info = await self._extract_user_info(page, cookies_list)
                selected_id = str(user_info.user_id or "").strip()
                if not selected_id or selected_id.isdigit():
                    return LoginResult(status=LoginStatus.SCANNED, message="已扫码，正在读取视频号账号信息")

                # Selection may issue new cookies; persist the selected session.
                cookies_list = await context.cookies()
                cookies_dict = {c["name"]: c["value"] for c in cookies_list}

                try:
                    full_state = await context.storage_state()
                except Exception as e:
                    logger.error(f"[Tencent] storage_state failed: {e}")
                    full_state = None

                # The worker publishes the result before cleaning up the browser.

                logger.info(f"[Tencent] Login confirmed: finder_username={user_info.user_id}")

                return LoginResult(
                    status=LoginStatus.CONFIRMED,
                    message="Login successful",
                    cookies=cookies_dict,
                    user_info=user_info,
                    full_state=full_state
                )

            # 风控/人工验证码：会话保持，提示用户手动完成验证
            try:
                risk_msg = await risk_control_detected(page, "tencent")
            except Exception:
                risk_msg = None
            if risk_msg:
                logger.warning(f"[Tencent] Risk control detected: {risk_msg}")
                return LoginResult(status=LoginStatus.RISK_CONTROL, message=risk_msg)

            if session.get("login_scan_reported") or await scan_confirmation_visible(page):
                session["login_scan_reported"] = True
                return LoginResult(status=LoginStatus.SCANNED, message="已扫码，请在手机上确认登录")

            return LoginResult(status=LoginStatus.WAITING, message="Waiting for scan")

        except Exception as e:
            logger.error(f"[Tencent] Poll failed: {e}")
            return LoginResult(status=LoginStatus.FAILED, message=str(e))

    async def cleanup_session(self, session_id: str):
        """清理Playwright会话"""
        # ✅ 使用 SessionManager 移除会话（内存 + Redis）
        session = tencent_session_manager.remove_session(session_id)
        if not session:
            return

        await _close_login_runtime(session.get("browser"), session.get("playwright"))

    async def sms_action(self, session_id, action, code=None, account_choice=None):
        if action != 'select_account':
            raise ValueError('请选择要登录的视频号')
        session = tencent_session_manager.get_session(session_id)
        if not session:
            raise ValueError('登录会话已过期，请重新扫码')
        from .tencent_selection import select_account
        await select_account(session['page'], account_choice)
        return {"success": True, "message": "已选择视频号，正在同步账号"}

    async def supports_api_login(self) -> bool:
        return False  # 需要Playwright

    # ========== Helper Methods ==========

    async def _extract_user_info(self, page: Page, cookies_list: list) -> UserInfo:
        """从页面提取用户信息（参考fetch_user_info_service的逻辑）"""
        try:
            # 等待页面完全加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=1000)
            except Exception:
                pass
            user_info = UserInfo()

            # The platform may hide the finder ID in its dashboard DOM. Read
            # the selected identity through the existing browser session.
            try:
                response = await page.context.request.get(
                    "https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/auth/auth_data",
                    headers={"Referer": "https://channels.weixin.qq.com/"},
                    timeout=2500,
                )
                payload = await response.json()
                if isinstance(payload, dict) and payload.get("ret") == 0:
                    selected = (payload.get("data") or {}).get("finderUser") or {}
                    selected_id = selected.get("username") or selected.get("finderUsername")
                    if isinstance(selected_id, str) and selected_id.strip() and not selected_id.isdigit():
                        return UserInfo(user_id=selected_id.strip(), name=selected.get("nickname") or selected_id.strip(),
                                        avatar=selected.get("headImgUrl") or "", extra={"finder_username": selected_id.strip()})
            except Exception:
                pass  # Pending selection and older platform versions use DOM fallback.

            # 调试：记录当前页面URL
            logger.info(f"[Tencent] Current page URL: {page.url}")

            # ⚠️ 方法1: 优先从DOM元素提取真正的finder_username（最可靠！）
            # selectors: ['xpath=//span[@id="finder-uid-copy"]', '.finder-uniq-id-wrap span', '#finder-uid-copy']
            try:
                for selector in ['xpath=//span[@id="finder-uid-copy"]', '.finder-uniq-id-wrap span', '#finder-uid-copy']:
                    try:
                        logger.debug(f"[Tencent] Trying selector: {selector}")
                        elem = await page.query_selector(selector)
                        if elem:
                            user_id_text = await elem.evaluate("el => (el.getAttribute('data-clipboard-text') || el.textContent || '').trim()")
                            logger.info(f"[Tencent] Found DOM element text: {user_id_text}")
                            if user_id_text and user_id_text.strip():
                                user_info.user_id = user_id_text.strip()
                                user_info.extra = {"finder_username": user_id_text.strip()}
                                logger.info(f"[Tencent] Extracted user_id from DOM: {user_info.user_id}")
                                break
                    except Exception as e:
                        logger.debug(f"[Tencent] Selector {selector} failed: {e}")
                        continue
            except Exception as e:
                logger.warning(f"[Tencent] DOM extraction failed: {e}")

            # 方法2: 从JS全局变量提取（补全 name/avatar；user_id 仅在缺失时使用，避免覆盖 DOM 提取的 finder-uid）
            try:
                js_info = await page.evaluate("""() => {
                    if (window.__INITIAL_STATE__?.userInfo) return window.__INITIAL_STATE__.userInfo;
                    if (window.userInfo) return window.userInfo;
                    if (window.__NEXT_DATA__?.props?.pageProps?.user) return window.__NEXT_DATA__.props.pageProps.user;
                    return null;
                }""")

                if js_info and isinstance(js_info, dict):
                    if not user_info.user_id:
                        finder_username = js_info.get("finderUsername", js_info.get("finderId", ""))
                        if finder_username:
                            user_info.user_id = finder_username
                            user_info.extra = {"finder_username": finder_username}
                            logger.info(f"[Tencent] Fallback to JS finderUsername: {user_info.user_id}")

                    if not user_info.name:
                        user_info.name = js_info.get("name", js_info.get("nickname", js_info.get("nickName", "")))
                    if not user_info.avatar:
                        user_info.avatar = js_info.get("headImgUrl", js_info.get("avatar", ""))
            except Exception as e:
                logger.warning(f"[Tencent] JS user info failed: {e}")

            # 方法2.5: 从DOM提取昵称/头像（JS 取不到时常见）
            if not user_info.name:
                for selector in [".finder-nickname", ".nickname", ".name", "span[class*='nickname']", "div[class*='nickname']"]:
                    try:
                        h = await page.query_selector(selector)
                        if h:
                            text = (await h.inner_text()) or ""
                            text = text.strip()
                            if text:
                                user_info.name = text.split("\n")[0].strip()
                                break
                    except Exception:
                        continue

            # 方法2.6: 再兜底一次（避免 .name 命中无关元素）
            if not user_info.name:
                try:
                    candidate = await page.evaluate(
                        """() => {
                          const sels = [
                            '.finder-nickname',
                            '.finder-username',
                            '[data-testid*=\"nickname\"]',
                            'header [class*=\"nickname\"]',
                            'header [class*=\"name\"]',
                          ];
                          for (const sel of sels) {
                            const el = document.querySelector(sel);
                            if (!el) continue;
                            const t = (el.textContent || '').trim();
                            if (t && t.length >= 2 && t.length <= 64) return t.split('\\n')[0].trim();
                          }
                          const title = (document.title || '').trim();
                          if (title && !title.includes('视频号') && title.length <= 64) return title;
                          return '';
                        }"""
                    )
                    if isinstance(candidate, str) and candidate.strip():
                        user_info.name = candidate.strip()
                except Exception:
                    pass

            if not user_info.avatar:
                for selector in [".finder-avatar img", ".avatar img", "img[src*='head']", "img[class*='avatar']"]:
                    try:
                        img = await page.query_selector(selector)
                        if img:
                            src = await img.get_attribute("src")
                            if src and src.strip():
                                user_info.avatar = src.strip()
                                break
                    except Exception:
                        continue

            if not user_info.avatar:
                try:
                    candidate = await page.evaluate(
                        """() => {
                          const imgs = Array.from(document.images || []);
                          for (const img of imgs) {
                            const src = (img.currentSrc || img.src || '').trim();
                            if (!src) continue;
                            if (src.startsWith('data:')) continue;
                            const alt = (img.alt || '').trim();
                            const cls = (img.className || '').toString();
                            if (/avatar|head|portrait|finder/i.test(src) || /头像|avatar|head/i.test(alt) || /avatar|head/i.test(cls)) {
                              return src;
                            }
                          }
                          return '';
                        }"""
                    )
                    if isinstance(candidate, str) and candidate.strip():
                        user_info.avatar = candidate.strip()
                except Exception:
                    pass

            # 方法3: 从Cookie提取（最后兜底，注意这些是数字ID不是真正的finder_username）
            if not user_info.user_id:
                for c in cookies_list:
                    if c["name"] == "finder_username":
                        user_info.user_id = c["value"]
                        user_info.extra = {"finder_username": c["value"]}
                        logger.warning(f"[Tencent] Fallback to cookie (may be numeric ID): {user_info.user_id}")
                        break

            # 兜底：若昵称仍为空且 user_id 可用，至少不要返回 None
            if not user_info.name and user_info.user_id:
                user_info.name = str(user_info.user_id)

            logger.info(f"[Tencent] Final extracted user_info: user_id={user_info.user_id}, name={user_info.name}")
            return user_info

        except Exception as e:
            logger.error(f"[Tencent] Extract user info failed: {e}")
            return UserInfo()
