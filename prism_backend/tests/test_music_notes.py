"""Offline safety regressions. No login state, uploads, or real publication."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fastapi_app.services import tool_catalog
from fastapi_app.schemas.publish import NotePublishRequest
from uploader.note_music import matches_music, verify_choice


def test_music_checks_exact_credit_and_rechecks_editor():
    track = {"song": "测试歌曲（片段）", "credit": "艺人甲、艺人乙"}
    verify_choice(track, "测试歌曲(片段)", "艺人乙", track["song"])
    verify_choice(None, "", "", "")
    assert not matches_music("艺人乙", "艺人乙翻唱团", "", "艺人乙")
    assert not matches_music("测试歌曲 DJ版", "艺人乙", "测试歌曲", "艺人乙")
    for music, text in [(None, ""), (track, ""), (track, "自动推荐曲"), ({**track, "credit": "乙"}, track["song"])]:
        with pytest.raises(RuntimeError):
            verify_choice(music, "", "艺人乙", text)


@pytest.mark.parametrize("preview", [True, False])
def test_channels_tool_discovery_and_execution(monkeypatch, tmp_path, preview):
    from fastapi_app.agent.mcp_server import _collect_tools
    from uploader.tencent_uploader.note import ChannelsNote
    tool = "preview_note_channels" if preview else "publish_note_to_channels"
    props = _collect_tools()[tool]["inputSchema"]["properties"]
    assert {"bgm", "bgm_artist", "collection", "images", "expected_name"} <= props.keys()
    inputs = [tmp_path / "b.png", tmp_path / "a.png"]
    for image in inputs:
        image.write_bytes(b"image")

    async def main(self):
        assert self.images == list(map(str, inputs))
        assert self.preview_only is preview
        assert self.collection == "栏目" and self.bgm_artist == "歌手"
        return {"success": True, "preview_only": self.preview_only}

    monkeypatch.setattr(ChannelsNote, "main", main)
    result = asyncio.run(tool_catalog.invoke(tool, account_file="local", title="标题", images=inputs,
                                             collection="栏目", bgm_artist="歌手"))
    assert result == {"success": True, "preview_only": preview}


def test_channels_note_request_and_batch_dispatch(monkeypatch, tmp_path):
    from myUtils.batch_publish_service import BatchPublishService
    from uploader.tencent_uploader.note import ChannelsNote
    req = NotePublishRequest(platform=2, accounts=["local"], image_ids=[2, 1], title="标题")
    assert req.image_ids == [2, 1]
    image = tmp_path / "a.png"
    image.write_bytes(b"image")
    called = []

    async def main(self):
        called.append((self.title, self.bgm, self.bgm_artist, self.collection, self.images))
        return {"success": True}

    monkeypatch.setattr(ChannelsNote, "main", main)
    args = dict(platform=2, account_id="local", cookie_file="local", title="标题", description="正文",
                images=[str(image)], tags=[], publish_date=0, data={"account_name": "昵称"},
                ps={"bgm": "曲名", "bgm_artist": "歌手", "collection": "栏目"})
    service = BatchPublishService()
    assert asyncio.run(service._publish_note(**args))["success"]
    args["ps"]["save_as_draft"] = True
    with pytest.raises(ValueError):
        asyncio.run(service._publish_note(**args))
    assert called == [("标题", "曲名", "歌手", "栏目", [str(image)])]


def test_douyin_status_tool(monkeypatch):
    from uploader.douyin_uploader import note_checks
    status = AsyncMock(return_value={"found": True})
    monkeypatch.setattr(note_checks, "lookup", status)
    result = asyncio.run(tool_catalog.invoke("preview_note_status_douyin", account_file="local",
                                             expected_name="昵称", title="标题"))
    assert result["found"]
    status.assert_awaited_once_with("local", "昵称", "标题", "")


def test_channels_status_is_read_only(monkeypatch):
    from uploader.tencent_uploader.note import ChannelsNote

    async def main(self):
        assert self.preview_only and self.status_only and not self.images
        return {"success": True, "found": False}

    monkeypatch.setattr(ChannelsNote, "main", main)
    result = asyncio.run(tool_catalog.invoke("preview_note_status_channels", account_file="local",
                                             expected_name="名字", title="题目"))
    assert result == {"success": True, "found": False}


def test_channels_rejects_default_music_same_song_other_artist_or_missing_images(tmp_path):
    from uploader.tencent_uploader.note import ChannelsNote
    image = tmp_path / "photo.png"
    image.write_bytes(b"mock")
    app = ChannelsNote("local", "标题", [str(image)], note="正文", tags=["话题"],
                       bgm="歌名", bgm_artist="歌手")
    page = SimpleNamespace(url="https://channels.weixin.qq.com/platform/post/finderNewLifeCreate")
    button = SimpleNamespace(count=AsyncMock(return_value=1), is_enabled=AsyncMock(return_value=True),
                             get_attribute=AsyncMock(return_value="primary"), click=AsyncMock())
    slides = SimpleNamespace(evaluate_all=AsyncMock(return_value=[True]))
    title = SimpleNamespace(input_value=AsyncMock(return_value="标题"))
    editor = SimpleNamespace(inner_text=AsyncMock(return_value="正文\n#话题"))
    page.locator = lambda selector: SimpleNamespace(inner_text=AsyncMock(return_value="不显示位置"))
    track = {"song": "歌名", "credit": "歌手"}
    for display in ("歌名 - 其他人", "推荐音乐 - 歌手", "歌名", "歌名 - 歌手"):
        app.music_row = lambda _: SimpleNamespace(locator=lambda s: SimpleNamespace(inner_text=AsyncMock(return_value=display)))
        check = app.verify(page, slides, title, editor, track, button)
        if display == "歌名 - 歌手":
            asyncio.run(check)
        else:
            with pytest.raises(RuntimeError):
                asyncio.run(check)
    slides.evaluate_all.return_value = []
    with pytest.raises(RuntimeError):
        asyncio.run(app.verify(page, slides, title, editor, track, button))
    button.click.assert_not_awaited()


def test_douyin_rechecks_track_in_editor_after_search_is_closed():
    from uploader.douyin_uploader.note_checks import verify_editor
    app = SimpleNamespace(title="标题", tags=["话题"], note="正文", collection="", image_paths=["file"],
                          bgm_artist="歌手", bgm="歌曲", music={"song": "歌曲", "credit": "歌手"})
    one = AsyncMock(return_value=1)
    empty = AsyncMock(return_value=0)
    page = SimpleNamespace(wait_for_timeout=AsyncMock())

    def locator(selector):
        if "placeholder" in selector and "标题" in selector:
            return SimpleNamespace(count=one, input_value=AsyncMock(return_value="标题"))
        if "zone-container" in selector:
            return SimpleNamespace(inner_text=AsyncMock(return_value="正文 #话题"))
        if "carousel" in selector:
            return SimpleNamespace(count=one)
        if "sub-desc-title" in selector:
            return SimpleNamespace(count=one, inner_text=AsyncMock(return_value="其他歌曲"))
        return SimpleNamespace(count=empty)

    page.locator = locator
    with pytest.raises(RuntimeError, match="未保留"):
        asyncio.run(verify_editor(page, app))


def test_album_creation_is_explicit(monkeypatch):
    from uploader.douyin_uploader import note_checks
    check = AsyncMock(return_value={"success": True, "status": "would_save"})
    monkeypatch.setattr(note_checks, "prepare_collection", check)
    value = asyncio.run(tool_catalog.invoke("create_note_collection_douyin", account_file="local",
                                            expected_name="昵称", collection="栏目"))
    assert value["status"] == "would_save"
    check.assert_awaited_once_with("local", "昵称", "栏目", False)


def test_channels_delayed_album_creation_only_rechecks_existing(monkeypatch, tmp_path):
    from uploader.tencent_uploader import note
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def playwright():
        yield object()

    page = SimpleNamespace(set_default_timeout=lambda _: None, close=AsyncMock())
    context = SimpleNamespace(new_page=AsyncMock(return_value=page))
    browser = SimpleNamespace(new_context=AsyncMock(return_value=context), close=AsyncMock())
    monkeypatch.setattr(note, "launch_optional_browser", AsyncMock(return_value=browser))
    monkeypatch.setattr(note, "async_playwright", playwright)
    monkeypatch.setattr(note, "build_context_options", lambda **kwargs: {})
    image = tmp_path / "a.png"
    image.write_bytes(b"test")
    app = note.ChannelsNote("local", "标题", [str(image)], create_collection=True, collection="栏目")
    calls = []

    async def prepare(_):
        calls.append(app.create_collection)
        if len(calls) == 1:
            raise note._RecheckAlbum()
        return {"success": True}

    app.prepare = prepare
    assert asyncio.run(app.main())["success"]
    assert calls == [True, False]
    page.close.assert_awaited_once()


def test_note_readback_does_not_drop_new_works_without_metrics(monkeypatch):
    from fastapi_app.services import creator_center_crawler as cc
    data = {"aweme_list": [{"aweme_id": "51", "item_title": "本期", "desc": "正文",
                            "author": {"uid": "test"}, "images": [{}, {}],
                            "music": {"author": "歌手", "title": "曲名"}}]}
    client = AsyncMock()
    client.__aenter__.return_value.get.return_value = SimpleNamespace(status_code=200, json=lambda: data)
    monkeypatch.setattr(cc.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(cc, "_read_cookie_for", lambda *_: {})
    monkeypatch.setattr(cc, "_extract_cookie_header", lambda *_: "placeholder")
    result = asyncio.run(cc.crawl_douyin_account({"user_id": "test"}, note_readback=True))
    row, = result["works"]
    assert row["itemTitle"] == "本期" and row["imageCount"] == 2
    assert row["workUrl"].endswith("/note/51")
    assert row["music"]["credit"] == "歌手"
    assert "likes" not in row



@pytest.mark.parametrize("result", ["verified", "immediate", "expired", "unknown", "cancelled"])
def test_douyin_single_submit(monkeypatch, result):
    from platforms import publish_verification as pv
    from uploader.douyin_uploader.note_checks import submit_once
    page = SimpleNamespace(url="https://creator.douyin.com/upload", wait_for_timeout=AsyncMock())
    success = "https://creator.douyin.com/creator-micro/content/manage?tab=all"

    async def click(**kwargs):
        if result == "immediate":
            page.url = success

    async def verify(target, metadata):
        assert target is page and metadata["platform"] == 3
        if result == "verified":
            page.url = success
        if result == "cancelled":
            raise asyncio.CancelledError()
        return result != "expired"

    monkeypatch.setattr(pv, "code_input", AsyncMock(return_value=object()))
    verification = AsyncMock(side_effect=verify)
    monkeypatch.setattr(pv, "verify_page", verification)
    button = SimpleNamespace(click=AsyncMock(side_effect=click))
    call = submit_once(page, button, "测试名称")
    if result in ("expired", "unknown", "cancelled"):
        with pytest.raises(asyncio.CancelledError if result == "cancelled" else RuntimeError):
            asyncio.run(call)
    else:
        asyncio.run(call)
    button.click.assert_awaited_once()
    assert verification.await_count == (0 if result == "immediate" else 1)


def test_only_allow_otp_reply_in_work_mode():
    from utils.phase0_boundary import permitted
    for endpoint in ("submit-code", "resend-code"):
        path = "/api/v1/verification/" + endpoint
        assert not permitted("POST", path)
        assert permitted("POST", path, mode="work")
    assert not permitted("POST", "/api/v1/verification/callback", mode="work")


def test_xhs_note_preflight_and_single_click(monkeypatch):
    from uploader.xiaohongshu_uploader.main_refactored import (
        XiaoHongShuNote, XiaohongshuPublishBlocked, XiaohongshuPublishTimeout,
    )
    from fastapi_app.agent.mcp_server import _collect_tools
    assert "expected_name" in _collect_tools()["publish_note_to_xiaohongshu"]["inputSchema"]["properties"]
    app = XiaoHongShuNote(["one.png", "two.png"], "测试正文", ["主题"], 0, "local",
                          title="标题", expected_name="测试")
    result = {"code": 0, "data": {"redId": "bound", "userName": "测试"}}
    app.check_profile(result, "bound")
    with pytest.raises(XiaohongshuPublishBlocked):
        app.check_profile(result, "other")
    result["data"]["userName"] = "另一个账号"
    with pytest.raises(XiaohongshuPublishBlocked):
        app.check_profile(result, "bound")
    draft = {"text": "测试正文\n#主题  ", "topics": ["主题"]}
    assert app.check_note_preview({"title": "标题"}, draft)["image_count"] == 2
    for bad in ({"topics": []}, {"text": "内容不一致"}, {"text": "测试正文\n#主题 #主题"}):
        with pytest.raises(XiaohongshuPublishBlocked):
            app.check_note_preview({"title": "标题"}, {**draft, **bad})
    button = SimpleNamespace(wait_for=AsyncMock(), click=AsyncMock(), count=AsyncMock(return_value=1))
    page = SimpleNamespace(locator=lambda *_: SimpleNamespace(filter=lambda **_: button),
                           wait_for_url=AsyncMock(side_effect=TimeoutError()))
    with pytest.raises(XiaohongshuPublishTimeout):
        asyncio.run(app.submit_note_once(page))
    button.click.assert_awaited_once()
    app.preview_only = True
    with pytest.raises(XiaohongshuPublishBlocked):
        asyncio.run(app.submit_note_once(page))
    button.click.assert_awaited_once()


@pytest.mark.parametrize("points, hit, ok", [
    ([], True, False), ([[.5, .5]], False, False), ([[.5, .5], [.8, .5]], True, False),
    ([[.5, .5]], True, True),
])
def test_xhs_custom_footer_matches_only_one_visible_label(monkeypatch, points, hit, ok):
    from uploader.xiaohongshu_uploader import note_submit
    box = {"x": 55, "y": 130, "width": 300, "height": 60}
    footer = SimpleNamespace(wait_for=AsyncMock(), bounding_box=AsyncMock(return_value=box),
                             evaluate=AsyncMock(return_value=hit), screenshot=AsyncMock(return_value=b"fixture"))
    page = SimpleNamespace(locator=lambda _: footer, wait_for_timeout=AsyncMock())
    monkeypatch.setattr(note_submit, "_recognize", lambda image: points)
    if not ok:
        with pytest.raises(RuntimeError):
            asyncio.run(note_submit.locate_publish_label(page))
    else:
        target, position = asyncio.run(note_submit.locate_publish_label(page))
        assert target is footer and position == {"x": 150, "y": 30}
        assert footer.evaluate.await_args.args[1] == [205, 160]


def test_xhs_note_collection_tool(monkeypatch, tmp_path):
    from uploader.xiaohongshu_uploader.main_refactored import XiaoHongShuNote
    from fastapi_app.agent.mcp_server import _collect_tools
    tool = "preview_note_xiaohongshu"
    assert "collection" in _collect_tools()[tool]["inputSchema"]["properties"]
    image = tmp_path / "image.png"
    image.write_bytes(b"fixture")

    async def main(self):
        assert self.expected_name == "测试" and self.collection == "每日栏目"
        assert self.preview_only
        self.preview_result = {"success": True, "published": False}

    monkeypatch.setattr(XiaoHongShuNote, "main", main)
    result = asyncio.run(tool_catalog.invoke(tool, account_file=str(image), images=[str(image)],
                                             title="标题", expected_name="测试", collection="每日栏目"))
    assert result["success"] and result["published"] is False
