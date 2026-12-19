"""Manage the bound creator's recent notes without touching local analytics or presets."""
import json
import re
from contextlib import suppress
from urllib.parse import parse_qs, urlsplit

from utils.phase0_boundary import read_local_mode

from .creator_center_crawler import _xhs_datetime

_CREATOR = "creator.xiaohongshu.com"
_MANAGER = f"https://{_CREATOR}/new/note-manager"
_PROFILE = "/api/galaxy/user/info"
_POSTED = "/api/galaxy/v2/creator/note/user/posted"
_deleting = set()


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


def _target_index(notes, note_id, title):
    matches = [i for i, row in enumerate(notes) if row["id"] == note_id]
    if len(matches) != 1 or notes[matches[0]]["title"] != title:
        raise NoteError("笔记已移除或标题已变化，请刷新列表后核对。")
    if sum(row["title"] == title for row in notes) > 1:
        raise NoteError("当前列表存在同名笔记，无法唯一定位删除按钮。")
    return matches[0]


async def _open_confirmation(page, notes, index):
    card = page.locator(".note-card").nth(index)
    label = card.locator(".note-card__title")
    if (await label.inner_text(timeout=7000)).strip() != notes[index]["title"]:
        raise NoteError("笔记列表顺序发生变化，请刷新后重试。")
    tooltips = page.locator('[role="tooltip"]:visible, [class*="tooltip"]:visible')
    for action in await card.locator(".note-card__action-btn").all():
        await action.hover(timeout=3000)
        await page.wait_for_timeout(450)
        if await tooltips.filter(has_text=re.compile(r"^\s*删除\s*$")).count():
            await action.click(timeout=3000)
            return
    raise NoteError("这篇笔记当前没有可用的删除入口。")


def _is_delete_request(request):
    path = urlsplit(request.url).path.lower()
    return request.method in ("POST", "DELETE") and "note" in path and ("delete" in path or "remove" in path)


def _matches_target(request, note_id):
    url = urlsplit(request.url)
    if url.scheme != "https" or url.hostname not in {_CREATOR, "edith.xiaohongshu.com"}:
        return False
    fields = parse_qs(url.query)
    if request.post_data:
        try:
            data = json.loads(request.post_data)
        except ValueError:
            data = parse_qs(request.post_data)
        if not isinstance(data, dict):
            return False
        for key, value in data.items():
            fields.setdefault(key, []).extend(value if isinstance(value, list) else [value])
    ids = [value for key, values in fields.items()
           if key.lower() in ("id", "noteid", "note_id", "note_ids", "noteids") for value in values]
    return ids == [note_id]


async def _delete_and_verify(page, bound_id, notes, note_id, title):
    index = _target_index(notes, note_id, title)
    submitted = False
    confirmed = False

    async def guard(route):
        nonlocal submitted
        if route.request.method in ("GET", "HEAD", "OPTIONS"):
            return await route.continue_()
        # During confirmation, only the one verified note mutation may leave the page.
        if not confirmed or submitted or read_local_mode() != "work":
            return await route.abort()
        if not _is_delete_request(route.request) or not _matches_target(route.request, note_id):
            return await route.abort()
        submitted = True
        await route.continue_()

    await page.route("**/*", guard)
    try:
        await _open_confirmation(page, notes, index)
        dialog = page.locator('[role=dialog]:visible, [class*="modal"]:visible, [class*="dialog"]:visible').filter(
            has_text=re.compile("删除")
        ).first
        await dialog.wait_for(state="visible", timeout=4500)
        button = dialog.get_by_text(re.compile(r"^(确认删除|确定删除|删除|确定|确认)$"))
        if await button.count() != 1:
            raise NoteError("未能唯一识别小红书的确认删除按钮。")
        async with page.expect_response(lambda r: _is_delete_request(r.request), timeout=12000) as receipt:
            confirmed = True
            await button.click(timeout=4000)
        response = await receipt.value
        if not submitted or not response.ok or (await response.json()).get("code") != 0:
            raise NoteError("小红书未确认删除，请刷新笔记列表核对。")
    except Exception as exc:
        if submitted:
            raise NoteError("删除请求已经发出，结果待核实。请刷新笔记列表，避免重复提交。") from exc
        if isinstance(exc, NoteError):
            raise
        raise NoteError("未能核实小红书的删除确认，操作已停止。") from exc

    try:
        await page.unroute("**/*", guard)
        refreshed = await _read_notes(page, bound_id)
        if not any(row["id"] == note_id for row in refreshed):
            return refreshed
    except Exception:
        pass
    raise NoteError("已收到小红书的删除回执，列表尚未核实，请稍后刷新。")


async def manage_notes(account_id, *, target=None):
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
                if target:
                    notes = await _delete_and_verify(page, bound_id, notes, *target)
                return {"success": True, "notes": notes, "deleted": bool(target)}
            finally:
                with suppress(Exception):
                    await ctx.close()
                with suppress(Exception):
                    await browser.close()
    except NoteError:
        raise
    except Exception as exc:
        raise NoteError("读取小红书笔记失败，请检查账号登录状态和网络连接。") from exc


async def delete_note(account_id, note_id, title, confirm):
    if read_local_mode() != "work" or confirm is not True:
        raise NoteError("仅可在本机工作模式确认删除单篇笔记。")
    if not isinstance(note_id, str) or not re.fullmatch(r"[0-9a-f]{24}", note_id) or not isinstance(title, str) or not title.strip():
        raise NoteError("请先选择一篇标题和链接完整的笔记。")
    if note_id in _deleting:
        raise NoteError("这篇笔记正在删除，请等待结果。")
    _deleting.add(note_id)
    try:
        return await manage_notes(account_id, target=(note_id, title))
    finally:
        _deleting.discard(note_id)
