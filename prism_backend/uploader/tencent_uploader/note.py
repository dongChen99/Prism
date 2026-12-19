"""视频号助手原生图文编辑器。只在校验完成后单次发表。"""
import re
from pathlib import Path
from urllib.parse import urlsplit

from myUtils.browser_context import build_context_options, launch_optional_browser
from utils.automation_provider import async_playwright
from uploader.note_music import matches_music, verify_choice
from .main import is_publish_request

HOME = "https://channels.weixin.qq.com/platform"
EDITOR = "/post/finderNewLifeCreate"


class _RecheckAlbum(Exception):
    """Creation dialog did not settle. Reopen only to select, never recreate."""


class ChannelsNote:
    def __init__(self, account_file, title, images, *, note="", tags=(), collection="",
                 bgm="", bgm_artist="", expected_name="", preview_only=False, headless=True,
                 create_collection=False, status_only=False):
        self.account_file = account_file
        self.title = title
        self.images = images
        self.note = note
        self.tags = tags
        self.collection = collection.strip()
        self.bgm = bgm.strip()
        self.bgm_artist = bgm_artist.strip()
        self.expected_name = expected_name.strip()
        self.preview_only = preview_only
        self.headless = headless
        self.status_only = status_only
        self.create_collection = create_collection
        if status_only:
            if not preview_only or not self.expected_name or not title.strip():
                raise ValueError("回查必须指定账号和标题")
            return
        if len(self.note) + sum(len(tag) + 2 for tag in self.tags) > 1000:
            raise ValueError("视频号图文正文和话题合计不能超过 1000 字")
        if not 1 <= len(images) <= 18 or any(Path(p).stat().st_size > 20 * 1024**2 for p in images):
            raise ValueError("视频号图文要求 1 至 18 张图片，每张不超过 20 MB")
        if not title.strip() or len(title) > 22:
            raise ValueError("视频号图文标题须为 1 至 22 字")

    async def main(self):
        async with async_playwright() as pw:
            browser = await launch_optional_browser(pw, platform="channels", headless=self.headless, browser="firefox")
            try:
                context = await browser.new_context(**build_context_options(storage_state=self.account_file))
                async def guard(route):
                    if is_publish_request(route.request.method, route.request.url):
                        await route.abort()
                    else:
                        await route.continue_()
                if self.preview_only:
                    await context.route("**/*", guard)
                page = await context.new_page()
                page.set_default_timeout(9000)
                if self.status_only:
                    return {"success": True, "found": await self.recent(page), "account_verified": True}
                try:
                    return await self.prepare(page)
                except _RecheckAlbum:
                    # This exception can only be raised before the publication button.
                    self.create_collection = False
                    await page.close()
                    fresh = await context.new_page()
                    fresh.set_default_timeout(9000)
                    return await self.prepare(fresh)
            finally:
                await browser.close()

    async def recent(self, page):
        await page.goto(HOME, wait_until="domcontentloaded", timeout=35000)
        user = page.locator("h2.finder-nickname:visible")
        try:
            await user.wait_for(timeout=13500)
        except Exception as exc:
            if "/login" in urlsplit(page.url).path:
                raise RuntimeError("视频号登录已过期，请在账号管理重新扫码绑定") from exc
            raise RuntimeError("未能核实视频号登录状态，已停止") from exc
        name = (await user.inner_text()).strip()
        if not name or self.expected_name and name != self.expected_name:
            raise RuntimeError("视频号当前登录账号与指定账号不符")
        await page.get_by_text("最近图文", exact=True).click()
        await page.locator(".weui-desktop-tab__nav_current").get_by_text("最近图文", exact=True).wait_for()
        await page.get_by_text("发表图文", exact=True).first.wait_for()
        await page.wait_for_timeout(1300)
        items = page.locator(".post-feed-item")
        text = "\n".join(await items.all_inner_texts())
        intro = self.note.strip().split("\n")[0]
        return self.title in text or (len(intro) >= 10 and intro in text)

    async def prepare(self, page):
        if await self.recent(page):
            raise RuntimeError("最近图文已有同标题作品，请勿重复发表")
        await page.get_by_text("发表图文", exact=True).first.click()
        await page.wait_for_url("**/platform/post/finderNewLifeCreate**", timeout=18000)
        await page.locator('input[placeholder*="填写标题"]:visible').wait_for(timeout=14000)
        await page.locator(".post-upload-wrap input[type=file]").set_input_files(self.images)
        slides = page.locator(".common-slider .slider-item img.slider-img")
        await slides.nth(len(self.images) - 1).wait_for(state="attached", timeout=45000)
        await page.wait_for_timeout(1800)
        title = page.locator('input[placeholder*="填写标题"]:visible')
        await title.fill(self.title)
        editor = page.locator(".input-editor:visible")
        await editor.click()
        await page.keyboard.insert_text(self.note)
        if self.tags:
            await page.keyboard.press("Enter")
        for tag in self.tags:
            await page.keyboard.type("#" + tag, delay=55)
            await page.keyboard.press("Space")
        await page.keyboard.press("Escape")
        await page.locator(".position-display").click()
        await page.get_by_text("不显示位置", exact=True).click()
        await page.wait_for_timeout(400)
        music = await self.select_music(page)
        await page.wait_for_timeout(900)
        button = page.locator(".form-btns button:visible").filter(has_text=re.compile(r"^\s*发表\s*$"))
        await self.verify(page, slides, title, editor, music, button)
        album = await self.select_collection(page) if self.collection else "none"
        if album in ("selected", "created"):
            await page.locator(".post-album-display").get_by_text(self.collection, exact=True).wait_for()
        await self.verify(page, slides, title, editor, music, button)
        result = {"platform": "channels", "kind": "note", "image_count": len(self.images),
                  "music": music, "collection": self.collection, "collection_status": album, "account_verified": True}
        if self.preview_only:
            return {**result, "success": True, "published": False, "preview_only": True}
        if self.collection and album not in ("created", "selected"):
            raise RuntimeError("未确认目标合集，已停止发表")
        await button.click(timeout=6000)
        # A slow redirect or missing response never justifies another click.
        try:
            await page.wait_for_url(lambda url: EDITOR not in str(url), timeout=25000)
        except Exception:
            pass
        try:
            found = await self.recent(await page.context.new_page())
        except Exception:
            found = False
        return {**result, "success": found, "status": "listed" if found else "unknown",
                "platform_readback": "recent_notes" if found else "unconfirmed",
                "message": "视频号最近图文已出现本篇" if found else "已点发表，尚未回查到本篇，请勿重复提交"}

    async def verify(self, page, slides, title, editor, music, button):
        if urlsplit(page.url).path != "/platform" + EDITOR:
            raise RuntimeError("未能确认视频号图文编辑页面")
        loaded = await slides.evaluate_all("els => els.map(e => e.complete && e.naturalWidth > 0)")
        if len(loaded) != len(self.images) or not all(loaded):
            raise RuntimeError("视频号图片数量或加载状态异常，已停止")
        if await title.input_value() != self.title:
            raise RuntimeError("视频号标题回读不一致")
        caption = self.note + ("\n" + " ".join("#" + t for t in self.tags) if self.tags else "")
        if " ".join((await editor.inner_text()).split()) != " ".join(caption.split()):
            raise RuntimeError("视频号正文或话题回读不一致")
        if "不显示位置" not in await page.locator(".post-position-wrap").inner_text():
            raise RuntimeError("视频号未能隐藏位置，请人工检查")
        if await button.count() != 1 or not await button.is_enabled() or "disabled" in (await button.get_attribute("class") or ""):
            raise RuntimeError("视频号发表按钮不可用")
        if music:
            display = await self.music_row(page).locator(".bgm-form-content-wrap .text:visible").inner_text(timeout=4000)
            song, sep, credit = display.strip().rpartition(" - ")
            if not sep or credit != music["credit"]:
                raise RuntimeError("视频号当前音乐署名不符，已停止发表")
            verify_choice(music, self.bgm, self.bgm_artist, song)
        elif self.bgm or self.bgm_artist or await self.music_row(page).locator(".bgm-form-content-wrap:visible").count():
            raise RuntimeError("视频号音乐设置未确认")

    async def select_collection(self, page):
        panel = page.locator(".post-album-wrap")
        display = panel.locator(".post-album-display")
        await display.click()
        create = panel.get_by_text("创建新合集", exact=True)
        await page.wait_for_timeout(1300)
        target = panel.get_by_text(self.collection, exact=True)
        if await target.count() == 1 and await target.is_visible():
            await target.click()
            return "selected"
        if not self.create_collection or not await create.is_visible():
            raise RuntimeError("未找到指定的视频号合集，请确认已有该合集或开启创建")
        if len(self.collection) > 10:
            raise ValueError("视频号新合集标题不能超过 10 字")
        await create.click(timeout=5000)
        dialog = page.locator(".weui-desktop-dialog:visible").filter(has_text="创建合集")
        field = dialog.locator(".create-collection-input input")
        await field.fill(self.collection)
        if await field.input_value() != self.collection:
            raise RuntimeError("视频号新合集名称回读不一致")
        if self.preview_only:
            await dialog.get_by_text("取消", exact=True).click()
            await dialog.wait_for(state="hidden")
            return "would_create"
        await dialog.get_by_text("创建", exact=True).click()
        try:
            await dialog.wait_for(state="hidden", timeout=12000)
        except Exception as exc:
            raise _RecheckAlbum() from exc
        await page.wait_for_timeout(1300)
        if (await display.inner_text()).strip() != self.collection:
            if not await create.is_visible():
                await display.click()
            await target.click(timeout=4500)
        return "created"

    @staticmethod
    def music_row(page):
        return page.locator(".form-item").filter(has=page.get_by_text("音乐", exact=True))

    async def select_music(self, page):
        row = self.music_row(page)
        await row.locator(".link-display-wrap").click()
        search = page.locator('input[placeholder*="搜索歌名"]:visible')
        if not self.bgm and not self.bgm_artist:
            await page.get_by_text("不添加音乐", exact=True).click()
            return None
        query = re.split(r"[（(]", self.bgm)[0].strip() or self.bgm
        await search.fill(" ".join(filter(None, (query, self.bgm_artist))))
        await search.press("Enter")
        await page.wait_for_timeout(2300)
        for entry in await page.locator(".link-list-options:visible .song-info .title:visible").all():
            text = (await entry.inner_text()).strip()
            song, sep, credit = text.rpartition(" - ")
            if sep and matches_music(song, credit, self.bgm, self.bgm_artist):
                card = page.locator(".bgm-item-wrap:visible").filter(has=page.get_by_text(text, exact=True))
                await card.hover()
                await card.get_by_role("button", name="选择", exact=True).click(timeout=4000)
                await search.wait_for(state="hidden", timeout=4000)
                return {"song": song, "credit": credit}
        raise RuntimeError("视频号曲库未匹配指定歌名或歌手，已停止发表")
