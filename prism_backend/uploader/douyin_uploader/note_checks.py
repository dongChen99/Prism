"""Safety checks for the creator's picture editor."""
import re
from pathlib import Path

from uploader.note_music import matches_music, verify_choice


async def bound_account(account_file, expected_name):
    from fastapi_app.services.creator_center_crawler import crawl_douyin_account
    from myUtils.cookie_manager import cookie_manager
    from platforms.path_utils import resolve_cookie_file

    if not expected_name:
        raise ValueError("请指定抖音账号昵称")
    accounts = [row for row in cookie_manager.list_flat_accounts()
                if row["platform"] == "douyin" and row["name"] == expected_name and row["user_id"]
                and Path(resolve_cookie_file(row["cookie_file"])).resolve() == Path(account_file).resolve()]
    if len(accounts) != 1:
        raise ValueError("未找到唯一匹配的本地抖音账号")
    result = await crawl_douyin_account(accounts[0], note_readback=True)
    return result


async def lookup(account_file, expected_name, title, note):
    if not title.strip():
        raise ValueError("请指定标题")
    result = await bound_account(account_file, expected_name)
    intro = (note or "").strip().split("\n")[0]
    found = []
    for row in result["works"]:
        text = row["title"]
        if title == row.get("itemTitle") or title in text or (len(intro) >= 10 and text.startswith(intro)):
            found.append({k: row.get(k) for k in ("workUrl", "publishedAt", "visibility", "publishStatus", "music", "imageCount")})
    return {"success": True, "found": bool(found), "works": found}


async def choose_music(page, title, artist):
    entries = [el for el in await page.get_by_text("选择音乐", exact=True).all() if await el.is_visible()]
    if not entries:
        raise RuntimeError("未找到图文选曲入口，已停止发布")
    await entries[-1].click(timeout=6000)
    sheet = page.locator(".semi-sidesheet-content:visible").first
    search = sheet.locator('input[placeholder*="搜索音乐"]')
    await search.wait_for(timeout=8000)
    base = re.split(r"[（(]", title)[0].strip() or title
    queries = dict.fromkeys(q for q in (base, " ".join(filter(None, (base, artist))), artist) if q)
    for query in queries:
        await search.fill(query)
        await search.press("Enter")
        await page.wait_for_timeout(2200)
        cards = sheet.locator('[class*="card-container-"]:visible')
        for _ in range(4):
            count = await cards.count()
            if not count:
                break
            for item, text in zip(await cards.all(), await cards.all_inner_texts()):
                lines = text.strip().splitlines()
                if len(lines) < 2 or not matches_music(lines[0], lines[1], title, artist):
                    continue
                song, credit = lines[0].strip(), lines[1].strip()
                name = item.locator('[class*="song-name-"]')
                apply = item.locator('[class*="apply-btn-"]')
                if await name.count() != 1 or await apply.count() != 1:
                    continue
                await item.hover(timeout=3500)
                current = (await item.inner_text()).strip().splitlines()
                if (await name.inner_text()).strip() != song or current[:2] != lines[:2]:
                    raise RuntimeError("曲库已刷新，无法确认歌曲与歌手")
                await apply.click(timeout=4500)
                await sheet.wait_for(state="hidden", timeout=7000)
                await page.wait_for_timeout(600)
                return {"song": song, "credit": credit}
            await cards.last.scroll_into_view_if_needed(timeout=3000)
            await page.wait_for_timeout(900)
            if await cards.count() <= count:
                break
    raise RuntimeError("抖音曲库未找到指定歌曲或歌手，已停止发布")


COLLECTION_BOX = '[class*="sel-area-"] .semi-select:not([class*="select-mix-type-"]):not([class*="sel-order-"]):visible, .semi-select[class*="select-collection-"]:visible'


async def select_collection(page, collection):
    box = page.locator(COLLECTION_BOX)
    await box.click(timeout=5500)
    options = page.locator('[role="listbox"] [role="option"]:visible')
    await options.first.wait_for(timeout=5500)
    await page.wait_for_timeout(2000)
    for option in await options.all():
        if (await option.inner_text()).strip() == collection or await option.get_by_text(collection, exact=True).count():
            await option.click(timeout=5000)
            return
    raise RuntimeError("未找到指定的抖音图文合集，请先在创作者中心确认")


async def verify_editor(page, app):
    await page.wait_for_timeout(500)
    title = page.locator('input[placeholder*="标题"]:visible')
    if await title.count() != 1 or await title.input_value() != app.title:
        raise RuntimeError("抖音图文标题回读不一致")
    editor = page.locator('.zone-container[contenteditable=true]:visible')
    body = await editor.inner_text()
    compact = lambda s: re.sub(r"[\s\u200b-\u200d\ufeff]", "", s)
    if compact(app.note) not in compact(body) or any(body.count("#" + tag) != 1 for tag in app.tags):
        raise RuntimeError("抖音图文正文或话题未正确填入")
    if await page.locator('.slick-slide:not(.slick-cloned) [class*="carousel-"] img').count() != len(app.image_paths):
        raise RuntimeError("图文图片数量不一致")
    if app.collection and app.collection not in ("不选择合集","不加入合集"):
        selected = page.locator(COLLECTION_BOX)
        if await selected.count() != 1 or app.collection not in (await selected.inner_text()).strip().splitlines():
            raise RuntimeError("未选中指定抖音合集，已停止发布")
    if app.bgm or app.bgm_artist:
        if await page.locator(".semi-sidesheet-content:visible").count():
            raise RuntimeError("抖音选歌面板未关闭，无法确认选择结果")
        selected = page.locator('[class*="container-del-"] [class*="sub-desc-title-"]:visible')
        text = await selected.inner_text() if await selected.count() == 1 else ""
        verify_choice(app.music, app.bgm, app.bgm_artist, text)
    if await page.locator('input[placeholder*="验证码"]:visible').count():
        raise RuntimeError("请先完成平台验证")


async def prepare_collection(account_file, expected_name, collection, create=False):
    """Open the creator's album manager. Only save an empty album, never add older works."""
    from myUtils.browser_context import launch_optional_browser
    from utils.automation_provider import async_playwright

    if not collection.strip() or len(collection) > 20 or collection != collection.strip():
        raise ValueError("抖音合集名需为 1 至 20 字，首尾不含空格")
    await bound_account(account_file, expected_name)
    async with async_playwright() as pw:
        browser = await launch_optional_browser(pw, platform="douyin", headless=True)
        try:
            ctx = await browser.new_context(storage_state=account_file)
            page = await ctx.new_page()
            page.set_default_timeout(9000)
            await page.goto("https://creator.douyin.com/creator-micro/content/manage",
                            wait_until="domcontentloaded", timeout=28000)
            entry = page.locator('button[class*=collection-entry-]:visible')
            await entry.wait_for(timeout=15000)
            guide = page.locator('button[class*=collection-relocation-btn]:visible')
            if await guide.count():
                await guide.first.click(timeout=3000)
            await entry.click()
            new_album = page.locator('button[class*=collection-create-button]:visible')
            await new_album.wait_for()
            await page.wait_for_timeout(1800)
            panel = page.locator('[class*="collection-manage-page-"]').first
            if await panel.get_by_text(collection, exact=True).count():
                return {"success": True, "status": "existing", "collection": collection}
            # Only create from a verified empty list. Never duplicate an album hidden on another page.
            if not await panel.get_by_text("你没有合集，点击创建合集", exact=True).is_visible():
                raise RuntimeError("账号已有其他合集，请在合集列表确认重名情况后再创建")
            await new_album.click()
            field = page.get_by_placeholder("请输入合集的标题", exact=True)
            await field.fill(collection)
            save = page.get_by_role("button", name="暂存", exact=True)
            if not await save.is_enabled() or await field.input_value() != collection:
                raise RuntimeError("平台不允许暂存该合集")
            if create is not True:
                return {"success": True, "status": "would_save", "collection": collection}
            await save.click(timeout=6000)
            try:
                await panel.get_by_text(collection, exact=True).first.wait_for(timeout=15000)
            except Exception:
                return {"success": False, "status": "unknown", "message": "已点暂存，请在合集管理核实，勿重复新建"}
            return {"success": True, "status": "saved", "collection": collection}
        finally:
            await browser.close()


async def submit_once(page, button, account):
    """Click only once. Leave the browser open during human verification."""
    from urllib.parse import urlsplit
    from platforms.publish_verification import code_input, publishing, verify_page

    metadata = publishing.get() or {"platform": 3, "account": account}
    await button.click(timeout=7000)
    attempted = False
    for _ in range(45):
        url = urlsplit(page.url)
        if url.hostname == "creator.douyin.com" and url.path.rstrip("/") == "/creator-micro/content/manage":
            return
        if getattr(page, "_prism_verification_error", None):
            raise RuntimeError("抖音短信验证失败，请核对作品状态")
        if not attempted and await code_input(page) is not None:
            attempted = True
            if not await verify_page(page, metadata):
                raise RuntimeError("抖音短信验证已超时或取消，请核对作品状态")
        await page.wait_for_timeout(900)
    raise RuntimeError("已点击发布，结果待核实，请查作品列表，勿重复提交")
