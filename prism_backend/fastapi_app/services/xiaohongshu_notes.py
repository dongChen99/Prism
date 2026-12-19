"""Read recent notes for the selected creator on explicit request."""
import json
import re
from contextlib import suppress
from urllib.parse import urlsplit

from .creator_center_crawler import _xhs_datetime

_CREATOR = "creator.xiaohongshu.com"
_MANAGER = f"https://{_CREATOR}/new/note-manager"
_PROFILE = "/api/galaxy/user/info"
_POSTED = "/api/galaxy/v2/creator/note/user/posted"


class NoteError(Exception):
    """A message safe for the local dashboard."""


def _is_creator_response(response, path):
    url = urlsplit(response.url)
    return url.scheme == "https" and url.hostname == _CREATOR and url.path == path


async def _read_notes(page, bound_id):
    async with page.expect_response(lambda r: _is_creator_response(r, _PROFILE), timeout=22000) as profile, \
            page.expect_response(lambda r: _is_creator_response(r, _POSTED), timeout=22000) as posted:
        await page.goto(_MANAGER, wait_until="domcontentloaded", timeout=22000)
        if "/login" in page.url:
            raise NoteError("小红书登录已过期，请在账号管理重新绑定。")
    identity = await (await profile.value).json()
    user = identity.get("data") or {}
    if identity.get("code") != 0 or bound_id not in {
        str(user[key]).strip() for key in ("redId", "userId") if user.get(key)
    }:
        raise NoteError("小红书当前登录身份和所选账号未能匹配。")
    result = await (await posted.value).json()
    rows = (result.get("data") or {}).get("notes")
    if result.get("code") != 0 or not isinstance(rows, list):
        raise NoteError("小红书未能返回有效笔记列表，请刷新。")
    notes = []
    for row in rows:
        note_id = str(row.get("id") or row.get("note_id") or "")
        if not re.fullmatch(r"[0-9a-f]{24}", note_id):
            raise NoteError("小红书返回了无法核实的笔记标识。")
        when = _xhs_datetime(row.get("post_time") or row.get("time"))
        notes.append({
            "id": note_id,
            "title": str(row.get("display_title") or row.get("title") or "").strip(),
            "published_at": when.strftime("%Y-%m-%d %H:%M") if when else "",
        })
    return notes


async def list_notes(account_id):
    from myUtils.automation_context_factory import create_context_with_policy
    from myUtils.cookie_manager import cookie_manager
    from utils.automation_provider import async_playwright

    if not isinstance(account_id, str) or not account_id:
        raise NoteError("请选择小红书账号。")
    account = cookie_manager.get_account_by_id(account_id)
    if not account or account.get("platform") != "xiaohongshu" or account.get("account_id") != account_id:
        raise NoteError("找不到所选小红书账号。")
    bound_id = str(account.get("user_id") or "").strip()
    if not bound_id or not account.get("cookie"):
        raise NoteError("请先在账号管理绑定小红书账号。")
    try:
        async with async_playwright() as pw:
            browser, ctx, _, _ = await create_context_with_policy(
                pw, platform="xiaohongshu", account_id=None, headless=True,
                storage_state=account["cookie"], force_ephemeral=True, disable_proxy=True,
            )
            try:
                page = await ctx.new_page()
                notes = await _read_notes(page, bound_id)
                return {"success": True, "notes": notes}
            finally:
                with suppress(Exception):
                    await ctx.close()
                with suppress(Exception):
                    await browser.close()
    except NoteError:
        raise
    except Exception as exc:
        raise NoteError("读取小红书笔记失败，请检查账号登录状态和网络连接。") from exc
