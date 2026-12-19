"""Prism 本地创作者中心深度爬虫服务（抖音 / 小红书 / B站 / 视频号）。

直接复用当前工作区 `cookie_manager` 的已登录账号会话，抓取 TikHub 公开接口拿不到的
创作者中心专业诊断字段：
- 抖音：work_list + overview/dashboard + fans + 单作品诊断（5秒跳出/5秒完播、2秒跳出、完播率、均播时长、涨粉）
- B站：member.bilibili.com 稿件全量 + 7 维度 30 天日报（播放/涨粉/评论/分享/硬币/收藏/弹幕/点赞）+ 单稿件详情
- 视频号：复用创作者后台浏览器会话提取真实播放量、完播率、均播时长、作品涨粉
- 小红书：创作者中心笔记分析（曝光量、封面点击率 CTR、观看时长、互动与涨粉）+ 30 天账号日报

所有采集结果统一通过 ``OfficialMediaStore.ingest(..., source_type="local_crawler")`` 幂等入库，
并自动同步回写 ``video_analytics``。登录态失效时明确返回中文原因，绝不编造任何指标。
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx
from loguru import logger

from fastapi_app.core.config import settings
from fastapi_app.services.official_media_store import OfficialMediaStore

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _extract_cookie_header(cookie_data: Any, domain_filter: Optional[str] = None) -> str:
    cookies: List[Dict[str, Any]] = []
    if isinstance(cookie_data, dict):
        if isinstance(cookie_data.get("cookies"), list):
            cookies = cookie_data["cookies"]
        elif isinstance(cookie_data.get("cookie_info"), dict) and isinstance(cookie_data["cookie_info"].get("cookies"), list):
            cookies = cookie_data["cookie_info"]["cookies"]
        elif isinstance(cookie_data.get("origins"), list):
            for origin in cookie_data["origins"]:
                if isinstance(origin, dict) and isinstance(origin.get("cookies"), list):
                    cookies.extend(origin["cookies"])
    elif isinstance(cookie_data, list):
        cookies = [c for c in cookie_data if isinstance(c, dict)]

    pairs: List[str] = []
    for c in cookies:
        name = c.get("name")
        value = c.get("value")
        if not name or value is None:
            continue
        if domain_filter:
            dom = str(c.get("domain") or "")
            if domain_filter not in dom:
                continue
        pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def _pct(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(str(val).replace("%", "").strip())
    except ValueError:
        return None
    if num < 0:
        return None
    return round(num * 100.0, 2) if num <= 1.0 and "%" not in str(val) else round(num, 2)


def _opt_num(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(round(float(str(val).replace(",", "").strip())))
    except ValueError:
        return None


def _interaction_count(value: Any) -> Optional[int]:
    """Only accept exact cumulative totals. A missing count differs from zero."""
    if isinstance(value, str):
        digits = value.strip().replace(",", "")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 19:
            return None
        value = int(digits)
    if type(value) is int and 0 <= value < 2**63:
        return value
    return None


def _opt_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return round(float(str(val).replace(",", "").strip()), 2)
    except ValueError:
        return None


def _six_months_ago_ts() -> int:
    return int((datetime.now() - timedelta(days=180)).timestamp())


def _list_platform_accounts(platform: str, account_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    from myUtils.cookie_manager import cookie_manager  # noqa: PLC0415

    aliases = {
        "channels": ("channels", "tencent"),
        "wechat": ("wechat_mp", "wechat"),
        "wechat_mp": ("wechat_mp", "wechat"),
    }.get(platform, (platform,))
    accounts = [
        acc for acc in cookie_manager.list_flat_accounts()
        if str(acc.get("platform") or "").lower() in aliases
    ]
    if account_ids:
        wanted = set(account_ids)
        accounts = [
            acc for acc in accounts
            if str(acc.get("account_id") or acc.get("id") or "") in wanted
        ]
    return accounts


def _read_cookie_for(account: Dict[str, Any]) -> Dict[str, Any]:
    from myUtils.cookie_manager import cookie_manager  # noqa: PLC0415

    return cookie_manager._read_cookie_file(account.get("cookie_file") or "") or {}


# ===========================================================================
# 1. B站创作者中心爬虫（member.bilibili.com 深度作品 + 7维日报）
# ===========================================================================


async def crawl_bilibili_account(account: Dict[str, Any]) -> Dict[str, Any]:
    cookie_data = _read_cookie_for(account)
    cookie_header = _extract_cookie_header(cookie_data, "bilibili.com") or _extract_cookie_header(cookie_data)
    if not cookie_header:
        raise RuntimeError("B站账号缺少有效 Cookie，请在账号管理重新登录")

    headers = {
        "User-Agent": DEFAULT_UA,
        "Cookie": cookie_header,
        "Referer": "https://member.bilibili.com/platform/home",
        "Origin": "https://member.bilibili.com",
    }
    public_uid = str(account.get("user_id") or "").strip()
    already = 0
    try:
        already = int(
            OfficialMediaStore().works_count_for(platform="bilibili", public_account_id=public_uid)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[CreatorCrawler] bilibili 历史数据查询失败，按首次全量处理: {exc}")
    # 首次全量、之后只补半年
    cutoff_sec = _six_months_ago_ts() if already > 0 else 0
    started_at = datetime.now().isoformat(timespec="seconds")

    async with httpx.AsyncClient(headers=headers, timeout=25.0, follow_redirects=True) as client:
        # 1. 验证登录态并拿稳定 mid / 昵称
        nav_resp = await client.get("https://api.bilibili.com/x/web-interface/nav")
        nav_json = nav_resp.json()
        nav_data = nav_json.get("data") or {}
        if nav_json.get("code") != 0 or not nav_data.get("isLogin"):
            raise RuntimeError("B站创作者中心登录态已过期，请先在内置电脑或账号管理重新登录")

        uid = str(nav_data.get("mid") or account.get("user_id") or "").strip()
        account_name = str(nav_data.get("uname") or account.get("name") or uid).strip()

        followers_total: Optional[int] = None
        try:
            rel_resp = await client.get(f"https://api.bilibili.com/x/relation/stat?vmid={uid}")
            rel_json = rel_resp.json()
            if rel_json.get("code") == 0:
                followers_total = _opt_num((rel_json.get("data") or {}).get("follower"))
        except Exception:
            pass

        # 2. 已发布稿件：不限页，翻到没有下一页（或越过时间窗口）为止
        works: List[Dict[str, Any]] = []
        seen_ids = set()
        for pn in range(1, 401):
            r = await client.get(
                "https://member.bilibili.com/x/web/archives",
                params={"status": "pubed", "pn": pn, "ps": 50, "coop": 1, "interactive": 1},
            )
            j = r.json()
            if j.get("code") != 0:
                if pn == 1:
                    raise RuntimeError(j.get("message") or "B站创作中心稿件接口返回错误")
                break
            items = (j.get("data") or {}).get("arc_audits") or []
            if not items:
                break
            hit_old = False
            for item in items:
                arc = item.get("Archive") or {}
                stat = item.get("stat") or {}
                wid = str(arc.get("bvid") or arc.get("aid") or "").strip()
                if not wid or wid in seen_ids:
                    continue
                ptime = _opt_num(arc.get("ptime"))
                if ptime and ptime < cutoff_sec and len(works) > 0:
                    hit_old = True
                    continue
                seen_ids.add(wid)
                raw_pic = str(arc.get("cover") or arc.get("pic") or "").strip()
                cover_url = f"https:{raw_pic}" if raw_pic.startswith("//") else (raw_pic or None)
                works.append(
                    {
                        "workId": wid,
                        "title": str(arc.get("title") or "").strip(),
                        "workUrl": f"https://www.bilibili.com/video/{arc['bvid']}" if arc.get("bvid") else None,
                        "coverUrl": cover_url,
                        "duration": _opt_num(arc.get("duration")),
                        "publishedAt": datetime.fromtimestamp(ptime).isoformat(timespec="seconds") if ptime else None,
                        "publishStatus": "已发布",
                        "visibility": "公开",
                        "views": _opt_num(stat.get("view")),
                        "likes": _opt_num(stat.get("like")),
                        "comments": _opt_num(stat.get("reply")),
                        "shares": _opt_num(stat.get("share")),
                        "favorites": _opt_num(stat.get("favorite")),
                        "extraMetrics": {
                            "coin": _opt_num(stat.get("coin")),
                            "danmaku": _opt_num(stat.get("danmaku")),
                        },
                    }
                )
            if hit_old or len(items) < 50:
                break

        # 3. 对最近 100 篇稿件补齐单稿件深度诊断（完播率 / 均播时长 / 点击率 / 涨粉）
        for work in works[:100]:
            bvid = work["workId"]
            if not bvid.startswith("BV"):
                continue
            try:
                dr = await client.get(
                    "https://member.bilibili.com/x/web/data/archive/detail",
                    params={"bvid": bvid},
                )
                dj = dr.json()
                ddata = dj.get("data") if dj.get("code") == 0 else None
                if isinstance(ddata, dict):
                    stat_d = ddata.get("stat") or ddata
                    extra = work.setdefault("extraMetrics", {})
                    if stat_d.get("full_play_ratio") is not None:
                        extra["fullPlayRate"] = _pct(stat_d.get("full_play_ratio"))
                    elif stat_d.get("play_complete_rate") is not None:
                        extra["fullPlayRate"] = _pct(stat_d.get("play_complete_rate"))
                    if stat_d.get("avg_play_time") is not None:
                        extra["avgPlayTimeSec"] = _opt_float(stat_d.get("avg_play_time"))
                    if stat_d.get("click_rate") is not None:
                        extra["coverCtr"] = _pct(stat_d.get("click_rate"))
                    if stat_d.get("fan") is not None:
                        extra["followCount"] = _opt_num(stat_d.get("fan"))
            except Exception:
                continue

        # 4. 7 维度 30 天日级运营报表
        day_map: Dict[str, Dict[str, Any]] = {}
        type_fields = (
            (1, "views", False),
            (2, "netFollowers", False),
            (3, "comments", False),
            (4, "shares", False),
            (5, "coins", True),
            (6, "favorites", False),
            (7, "danmaku", True),
            (8, "likes", False),
        )
        for t_code, field_name, is_extra in type_fields:
            try:
                pr = await client.get("https://member.bilibili.com/x/web/data/pandect", params={"type": t_code})
                pj = pr.json()
                if pj.get("code") != 0 or not isinstance(pj.get("data"), list):
                    continue
                for row in pj["data"]:
                    date_key = _opt_num(row.get("date_key"))
                    if not date_key:
                        continue
                    stat_date = datetime.fromtimestamp(date_key).strftime("%Y-%m-%d")
                    cur = day_map.setdefault(
                        stat_date,
                        {
                            "statDate": stat_date,
                            "views": None,
                            "likes": None,
                            "comments": None,
                            "shares": None,
                            "favorites": None,
                            "followersTotal": None,
                            "netFollowers": None,
                            "extraMetrics": {},
                        },
                    )
                    inc = _opt_num(row.get("total_inc"))
                    if inc is not None:
                        if is_extra:
                            cur["extraMetrics"][field_name] = inc
                        else:
                            cur[field_name] = inc
            except Exception:
                continue

        daily = sorted(day_map.values(), key=lambda x: x["statDate"])
        if followers_total is not None and daily:
            daily[-1]["followersTotal"] = followers_total

    return {
        "runId": f"local_bili_{secrets.token_hex(6)}",
        "platform": "bilibili",
        "publicAccountId": uid,
        "accountName": account_name,
        "followersTotal": followers_total,
        "sourcePage": f"https://space.bilibili.com/{uid}",
        "windowLabel": f"本地爬虫 · B站近半年{len(works)}篇稿件 + {len(daily)}天日报",
        "collectorVersion": "local-1.3.0",
        "startedAt": started_at,
        "works": works,
        "daily": daily,
    }


# ===========================================================================
# 2. 抖音创作者中心爬虫（creator.douyin.com 作品 + 5秒跳出/完播/均播 + 30天日报）
# ===========================================================================


_DOUYIN_COLLECTOR_VERSION = "local-1.5.0"


def _douyin_views(raw: Any, mirror: Any, private: bool, extra: Dict[str, Any]) -> Optional[int]:
    """Both counters refer to the same work list. Never substitute a period metric."""
    primary, alternate = _opt_num(raw), _opt_num(mirror)
    if primary is None or primary < 0:
        primary = alternate if alternate is not None and alternate >= 0 else None
    if private and primary == 0:
        extra.update(viewsStatus="private_zero_unverified", reportedViews=0)
        if alternate is not None:
            extra["reportedListViews"] = alternate
        return None
    return primary


def _check_creator_identity(expected: str, *observed: Any) -> None:
    identities = {str(x).strip() for x in observed if x is not None and str(x).strip()}
    if expected and identities and expected not in identities:
        raise RuntimeError("创作者中心账号与已绑定账号不一致，已停止本次写入，请重新核对绑定。")


async def crawl_douyin_account(account: Dict[str, Any], *, interactions_only: bool = False,
                               note_readback: bool = False) -> Dict[str, Any]:
    if note_readback:
        interactions_only = True
    cookie_data = _read_cookie_for(account)
    cookie_header = _extract_cookie_header(cookie_data, "douyin.com") or _extract_cookie_header(cookie_data)
    if not cookie_header:
        raise RuntimeError("抖音账号缺少有效 Cookie，请在账号管理重新登录")

    headers = {
        "User-Agent": DEFAULT_UA,
        "Cookie": cookie_header,
        "Referer": "https://creator.douyin.com/creator-micro/home",
        "Origin": "https://creator.douyin.com",
    }
    # Older local collectors stored unchecked private zeros, including older works.
    bound_id = str(account.get("user_id") or "").strip()
    public_account_id = bound_id or str(account.get("account_id") or "").strip()
    account_name = str(account.get("name") or public_account_id).strip()
    cutoff_sec = 0
    try:
        if not interactions_only and OfficialMediaStore().has_collected_works(
            platform="douyin", public_account_id=public_account_id, collector_version=_DOUYIN_COLLECTOR_VERSION,
        ):
            cutoff_sec = _six_months_ago_ts()
    except Exception:
        logger.warning("[CreatorCrawler] 抖音历史版本不可用，按首次全量处理")
    started_at = datetime.now().isoformat(timespec="seconds")

    works: List[Dict[str, Any]] = []
    day_map: Dict[str, Dict[str, Any]] = {}

    owner_verified = False
    publication_timezone = timezone(timedelta(hours=8)) if interactions_only else None
    async with httpx.AsyncClient(headers=headers, timeout=25.0, follow_redirects=not interactions_only) as client:
        # 1. 拉取创作者中心作品列表：不限页，翻到 has_more 为 false 为止
        #    （首次全量；窗口靠下面的 cutoff 提前停，别写死页数上限）
        cursor = 0
        seen = set()
        page_count = 0
        while True:
            page_count += 1
            if page_count > 400:  # 防死循环的硬保险，正常账号远到不了
                logger.warning(f"[CreatorCrawler] douyin 作品翻页超过 400 页，强制停止")
                break
            r = await client.get(
                "https://creator.douyin.com/janus/douyin/creator/pc/work_list",
                params={
                    "status": 0,
                    "count": 50,
                    "max_cursor": cursor,
                    "scene": "star_atlas",
                    "device_platform": "android",
                    "aid": 1128,
                },
            )
            if r.status_code in (401, 403):
                raise RuntimeError("抖音创作者中心登录态已失效，请在内置电脑或账号管理重新登录")
            if interactions_only and r.status_code != 200:
                raise RuntimeError("抖音创作者中心暂未返回作品互动数据")
            try:
                j = r.json()
            except Exception as exc:
                raise RuntimeError("抖音创作者中心返回非 JSON（可能需要重新扫码或通过浏览器扩展采集）") from exc
            aweme_list = j.get("aweme_list") or []
            if interactions_only and (j.get("status_code") not in (None, 0) or "aweme_list" not in j):
                raise RuntimeError("抖音创作者中心未返回可用的作品列表")
            if not aweme_list:
                if cursor == 0 and j.get("status_code") not in (None, 0):
                    raise RuntimeError(j.get("status_msg") or "抖音创作者中心未返回作品（请确认登录态）")
                break
            hit_old = False
            # The parallel list is keyed by work ID. Its order is not guaranteed.
            by_work = {str(row["id"]): row.get("metrics") or {} for row in (j.get("items") or [])
                       if isinstance(row, dict) and row.get("id")}
            for item in aweme_list:
                wid = str(item.get("aweme_id") or item.get("item_id") or "").strip()
                if not wid or wid in seen:
                    continue
                ctime = _opt_num(item.get("create_time"))
                if ctime and ctime < cutoff_sec:
                    hit_old = True
                    continue
                seen.add(wid)
                author = item.get("author") or {}
                owner_ids = [author.get(k) for k in ("unique_id", "short_id", "uid", "sec_uid")]
                _check_creator_identity(bound_id, *owner_ids)
                if interactions_only and bound_id in {str(k).strip() for k in owner_ids if k is not None}:
                    owner_verified = True
                if not bound_id and (author.get("unique_id") or author.get("short_id")):
                    public_account_id = str(author.get("unique_id") or author.get("short_id"))
                if author.get("nickname"):
                    account_name = str(author.get("nickname"))

                s = item.get("statistics") or {}
                video_obj = item.get("video") or {}
                cover_urls = (video_obj.get("cover") or {}).get("url_list") or []
                cover_url = cover_urls[0] if cover_urls else None
                private = (item.get("status") or {}).get("private_status") == 1
                published_at = (
                    datetime.fromtimestamp(ctime, tz=publication_timezone).isoformat(timespec="seconds")
                    if ctime else None
                )
                work = {
                    "workId": wid,
                    "title": str(item.get("desc") or item.get("item_title") or "").strip()[:300],
                    "workUrl": f"https://www.douyin.com/video/{wid}",
                    "coverUrl": cover_url,
                    "publishedAt": published_at,
                    "publishStatus": "已发布",
                    "visibility": "仅自己可见" if private else "公开",
                }
                if interactions_only:
                    deleted = (item.get("status") or {}).get("is_delete") in (True, "1")
                    if not ctime or ctime > datetime.now().timestamp() or deleted:
                        work["publishStatus"] = None
                    if note_readback:
                        # Recent or pending posts can appear before their engagement counters.
                        work["itemTitle"] = str(item.get("item_title") or "").strip()
                        images = item.get("images") or []
                        if isinstance(images, list) and images:
                            work["imageCount"] = len(images)
                            work["workUrl"] = f"https://www.douyin.com/note/{wid}"
                        music = item.get("music") or {}
                        if isinstance(music, dict) and music.get("title"):
                            work["music"] = {"song": music.get("title"), "credit": music.get("author")}
                        work["publishStatus"] = "作品列表已收录" if not deleted else "已删除"
                        works.append(work)
                        continue
                    work["likes"] = _interaction_count(s.get("digg_count"))
                    work["comments"] = _interaction_count(s.get("comment_count"))
                    if work["likes"] is not None or work["comments"] is not None:
                        works.append(work)
                    continue

                raw_dur = _opt_num(video_obj.get("duration") or item.get("duration"))
                duration = round(raw_dur / 1000) if raw_dur and raw_dur > 10000 else raw_dur

                extra: Dict[str, Any] = {}
                views = _douyin_views(s.get("play_count"), by_work.get(wid, {}).get("view_count"), private, extra)
                if s.get("avg_play_duration") is not None:
                    extra["avgPlayTimeSec"] = _opt_float(s.get("avg_play_duration"))
                if s.get("finish_rate") is not None or s.get("play_over_rate") is not None:
                    extra["fullPlayRate"] = _pct(s.get("finish_rate") if s.get("finish_rate") is not None else s.get("play_over_rate"))
                if s.get("five_second_play_rate") is not None:
                    c5 = _pct(s.get("five_second_play_rate"))
                    extra["completionRate5s"] = c5
                    if c5 is not None:
                        extra["bounceRate5s"] = round(100.0 - c5, 2)
                if s.get("two_second_bounce_rate") is not None:
                    extra["bounceRate2s"] = _pct(s.get("two_second_bounce_rate"))
                if s.get("new_fans_count") is not None:
                    extra["followCount"] = _opt_num(s.get("new_fans_count"))

                works.append(
                    {
                        **work,
                        "duration": duration,
                        "views": views,
                        "likes": _opt_num(s.get("digg_count")),
                        "comments": _opt_num(s.get("comment_count")),
                        "shares": _opt_num(s.get("share_count")),
                        "favorites": _opt_num(s.get("collect_count")),
                        "extraMetrics": extra,
                    }
                )
            if hit_old or not j.get("has_more") or not j.get("max_cursor") or j.get("max_cursor") == cursor:
                break
            cursor = j["max_cursor"]

        if interactions_only:
            if seen and not owner_verified:
                raise RuntimeError("抖音创作者中心未能核实当前账号")
            if seen and not works:
                raise RuntimeError("抖音作品列表未返回点赞或评论计数")
            return {"works": works}

        # 2. 通过 Prism 内嵌浏览器会话捕获 item_analysis/item_performance 与 overview（5秒完播/跳出、2秒跳出、CTR、均播时长）
        if works:
            try:
                from pathlib import Path  # noqa: PLC0415
                from myUtils.cookie_manager import cookie_manager  # noqa: PLC0415
                from utils.automation_provider import async_playwright  # noqa: PLC0415
                from myUtils.automation_context_factory import create_context_with_policy  # noqa: PLC0415

                cookie_path = Path(cookie_manager._resolve_cookie_path(account.get("cookie_file") or ""))
                if cookie_path.is_file():
                    state = json.loads(cookie_path.read_text(encoding="utf-8"))
                    pw = await async_playwright().start()
                    b = ctx = None
                    try:
                        b, ctx, _, _ = await create_context_with_policy(
                            pw,
                            platform="douyin",
                            account_id=None,
                            headless=True,
                            storage_state=state,
                            force_ephemeral=True,
                            disable_proxy=True,
                        )
                        page = await ctx.new_page()
                        perf_items: List[Dict[str, Any]] = []

                        async def _on_resp(resp):
                            u = resp.url
                            if "item_analysis/item_performance" in u:
                                try:
                                    j_perf = await resp.json()
                                    if isinstance(j_perf.get("items"), list):
                                        perf_items.extend(j_perf["items"])
                                except Exception:
                                    pass

                        page.on("response", _on_resp)
                        await page.goto(
                            "https://creator.douyin.com/creator-micro/data/stats/video",
                            wait_until="domcontentloaded",
                            timeout=25000,
                        )
                        await asyncio.sleep(4.5)

                        by_id = {w["workId"]: w for w in works}
                        for pitem in perf_items:
                            if not isinstance(pitem, dict):
                                continue
                            iid = str(pitem.get("item_id") or pitem.get("aweme_id") or "").strip()
                            target = by_id.get(iid)
                            if not target:
                                continue
                            ex = target.setdefault("extraMetrics", {})
                            for k_5c in ("completion_rate_5s", "five_second_play_rate", "play_5s_rate"):
                                if pitem.get(k_5c) is not None and ex.get("completionRate5s") is None:
                                    c5 = _pct(pitem.get(k_5c))
                                    ex["completionRate5s"] = c5
                                    if c5 is not None:
                                        ex["bounceRate5s"] = round(100.0 - c5, 2)
                            for k_5b in ("bounce_rate_5s", "five_second_bounce_rate"):
                                if pitem.get(k_5b) is not None and ex.get("bounceRate5s") is None:
                                    ex["bounceRate5s"] = _pct(pitem.get(k_5b))
                            for k_2b in ("bounce_rate_2s", "two_second_bounce_rate"):
                                if pitem.get(k_2b) is not None and ex.get("bounceRate2s") is None:
                                    ex["bounceRate2s"] = _pct(pitem.get(k_2b))
                            for k_fp in ("finish_rate", "play_over_rate", "full_play_rate", "completion_rate"):
                                if pitem.get(k_fp) is not None and ex.get("fullPlayRate") is None:
                                    ex["fullPlayRate"] = _pct(pitem.get(k_fp))
                            for k_avg in ("average_play_duration", "avg_play_duration", "avg_watch_time"):
                                if pitem.get(k_avg) is not None and ex.get("avgPlayTimeSec") is None:
                                    ex["avgPlayTimeSec"] = _opt_float(pitem.get(k_avg))
                            for k_ctr in ("cover_click_ratio", "cover_click_rate", "click_rate"):
                                if pitem.get(k_ctr) is not None and ex.get("coverCtr") is None:
                                    ex["coverCtr"] = _pct(pitem.get(k_ctr))
                            for k_fans in ("new_fans_count", "follow_cnt", "fans_inc"):
                                if pitem.get(k_fans) is not None and ex.get("followCount") is None:
                                    ex["followCount"] = _opt_num(pitem.get(k_fans))
                    finally:
                        if ctx:
                            await ctx.close()
                        if b:
                            await b.close()
                        await pw.stop()
            except Exception as exc:
                logger.warning(f"[CreatorCrawler] douyin browser item_analysis enrichment skipped: {exc}")

        # 3. 30 天账号日报（流量 + 粉丝）
        def ensure_day(raw_date: Any) -> Optional[Dict[str, Any]]:
            s = str(raw_date or "").strip()
            stat_date = f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s[:10]
            if len(stat_date) != 10 or stat_date[4] != "-":
                return None
            return day_map.setdefault(
                stat_date,
                {
                    "statDate": stat_date,
                    "views": None,
                    "likes": None,
                    "comments": None,
                    "shares": None,
                    "favorites": None,
                    "followersTotal": None,
                    "netFollowers": None,
                    "extraMetrics": {},
                },
            )

        def apply_metrics(metrics_list: Any) -> None:
            for m in metrics_list or []:
                eng = m.get("english_metric_name")
                for pt in m.get("trends") or []:
                    cur = ensure_day(pt.get("date_time"))
                    if not cur:
                        continue
                    val = pt.get("douyin_value") if pt.get("douyin_value") is not None else pt.get("value")
                    iv = _opt_num(val)
                    if iv is None:
                        continue
                    if eng == "play_cnt":
                        cur["views"] = iv
                    elif eng == "digg_cnt":
                        cur["likes"] = iv
                    elif eng == "comment_cnt":
                        cur["comments"] = iv
                    elif eng == "share_count":
                        cur["shares"] = iv
                    elif eng == "collect_cnt":
                        cur["favorites"] = iv
                    elif eng == "total_fans_cnt":
                        cur["followersTotal"] = iv
                    elif eng == "net_fans_cnt":
                        cur["netFollowers"] = iv
                    elif eng == "new_fans_cnt":
                        cur["extraMetrics"]["newFollowers"] = iv
                    elif eng == "cancel_fans_cnt":
                        cur["extraMetrics"]["unfollows"] = iv
                    elif eng == "homepage_view_cnt":
                        cur["extraMetrics"]["profileVisits"] = iv
                    elif eng == "publish_cnt":
                        cur["extraMetrics"]["publishedVideos"] = iv

        # The long window can return only total_fans_cnt. Always request the
        # 30-day performance series as well, even when the long call succeeded.
        dashboard = "https://creator.douyin.com/janus/douyin/creator/data/overview/dashboard"
        for path, span in ((dashboard, 180), (dashboard, 30), (dashboard + "/fans", 30)):
            try:
                dr = await client.get(f"{path}?recent_days={span}")
                if dr.status_code == 200:
                    apply_metrics((dr.json() or {}).get("metrics") or [])
            except (httpx.HTTPError, TypeError, ValueError, AttributeError):
                logger.warning("[CreatorCrawler] 抖音部分日报未返回可用数据")

    daily = sorted(day_map.values(), key=lambda x: x["statDate"])
    if not works and not daily:
        raise RuntimeError("抖音创作者中心未返回数据，请先检查抖音账号登录态后重试")

    window = "近半年增量" if cutoff_sec else "全量核对"
    uncertain = sum(w["extraMetrics"].get("viewsStatus") == "private_zero_unverified" for w in works)
    return {
        "runId": f"local_dy_{secrets.token_hex(6)}",
        "platform": "douyin",
        "publicAccountId": public_account_id,
        "accountName": account_name,
        "sourcePage": "https://creator.douyin.com/creator-micro/home",
        "windowLabel": f"本地爬虫 · 抖音{window} {len(works)} 条，{uncertain} 条私密零播放待核实，{len(daily)} 天日报",
        "collectorVersion": _DOUYIN_COLLECTOR_VERSION,
        "startedAt": started_at,
        "works": works,
        "daily": daily,
    }


# ===========================================================================
# 3. 视频号创作者后台爬虫（复用 channels_collector 深度字段）
# ===========================================================================


async def crawl_channels_account(account: Dict[str, Any]) -> Dict[str, Any]:
    from fastapi_app.services.channels_collector import (  # noqa: PLC0415
        collect_channels_creator_center,
        incremental_cutoff_ts,
    )

    started_at = datetime.now().isoformat(timespec="seconds")
    account_id = str(account.get("account_id") or account.get("id") or "")
    public_id = str(account.get("user_id") or account_id)

    # 首次全量、之后只补半年：判断「这个账号是否已经采过」。查 official_media 里
    # 该平台+该公开 ID 的作品数；为 0 才视为首次。
    already = 0
    try:
        already = int(
            OfficialMediaStore().works_count_for(platform="channels", public_account_id=public_id)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[CreatorCrawler] channels 历史数据查询失败，按首次全量处理: {exc}")
    since_ts = incremental_cutoff_ts() if already > 0 else None

    res = await collect_channels_creator_center(
        account_id=account_id,
        headless=True,
        max_pages=None,          # 不限页数：一直翻到没有下一页
        since_ts=since_ts,
        account_hint=account,
    )
    if not res.get("success"):
        raise RuntimeError(res.get("error") or "视频号创作者后台采集失败，请先在内置电脑重新扫码登录")

    account_info = res.get("account_info") or {}
    if account_info.get("id"):
        public_id = str(account_info["id"])
    account_name = str(account_info.get("name") or account.get("name") or account_id)

    works: List[Dict[str, Any]] = []
    for v in res.get("videos") or []:
        raw = v.get("raw_data") if isinstance(v.get("raw_data"), dict) else {}
        extra: Dict[str, Any] = {}
        if raw.get("fullPlayRate") is not None:
            extra["fullPlayRate"] = _pct(raw.get("fullPlayRate"))
        if raw.get("avgPlayTimeSec") is not None:
            extra["avgPlayTimeSec"] = _opt_float(raw.get("avgPlayTimeSec"))
        if raw.get("followCount") is not None:
            extra["followCount"] = _opt_num(raw.get("followCount"))
        if raw.get("recommendCount") is not None:
            extra["recommendCount"] = _opt_num(raw.get("recommendCount"))
        works.append(
            {
                "workId": str(v.get("video_id") or ""),
                "title": str(v.get("title") or "").strip()[:300],
                "workUrl": v.get("video_url"),
                "coverUrl": v.get("cover_url"),
                "duration": _opt_num(v.get("duration")),
                "publishedAt": v.get("publish_time"),
                "publishStatus": "已发布",
                "visibility": "公开",
                "views": _opt_num(v.get("play_count")),
                "likes": _opt_num(v.get("like_count")),
                "comments": _opt_num(v.get("comment_count")),
                "shares": _opt_num(v.get("share_count")),
                "favorites": _opt_num(v.get("collect_count")),
                "extraMetrics": extra,
            }
        )

    daily = [row for row in (res.get("daily") or []) if isinstance(row, dict)]
    window = "增量（近半年）" if since_ts else "首次全量"

    return {
        "runId": f"local_ch_{secrets.token_hex(6)}",
        "platform": "channels",
        "publicAccountId": public_id,
        "accountName": account_name,
        "followersTotal": _opt_num(account_info.get("fans")),
        "sourcePage": "https://channels.weixin.qq.com/platform/post/list",
        "windowLabel": f"本地爬虫 · 视频号{window}{len(works)}条视频 + {len(daily)}天日报",
        "collectorVersion": "local-1.4.0",
        "startedAt": started_at,
        "works": works,
        "daily": daily,
    }


# ===========================================================================
# 4. 小红书创作者中心爬虫（note-analyze + 30天日报）
# ===========================================================================


_XHS_TIMEZONE = timezone(timedelta(hours=8))


def _xhs_datetime(raw: Any) -> Optional[datetime]:
    """Creator Center uses local date strings as well as Unix seconds and milliseconds."""
    text = str(raw or "").strip()
    try:
        if text.isdigit():
            if len(text) == 8:
                return datetime.strptime(text, "%Y%m%d")
            if len(text) not in (10, 13):
                return None
            seconds = int(text) / (1000 if len(text) == 13 else 1)
            return datetime.fromtimestamp(seconds, tz=_XHS_TIMEZONE).replace(tzinfo=None)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(_XHS_TIMEZONE).replace(tzinfo=None) if dt.tzinfo else dt
    except (ValueError, OverflowError, OSError):
        return None


# Match complete series keys. A home visit, an impression and a read are distinct.
_XHS_DAILY = {
    "view_list": "views", "read_list": "views", "view_count_list": "views",
    "like_list": "likes", "comment_list": "comments", "share_list": "shares",
    "collect_list": "favorites", "net_rise_fans_count_list": "netFollowers",
    "net_fans_list": "netFollowers", "total_fans_count_list": "followersTotal",
    "total_fans_list": "followersTotal", "rise_fans_list": "newFollowers",
    "loss_fans_count_list": "unfollows", "cancel_fans_list": "unfollows",
    "home_view_list": "profileVisits", "publish_note_num_list": "publishedPosts",
    "impl_count_list": "exposureCount", "danmaku_list": "danmaku",
}
_XHS_EXTRA = {"profileVisits", "newFollowers", "unfollows", "publishedPosts", "exposureCount", "danmaku"}


def _merge_xhs_daily(data: Dict[str, Any], days: Dict[str, Dict[str, Any]]) -> None:
    for window in ("half_year", "ninety", "thirty", "seven", None):
        series = data.get(window) if window else data
        if not isinstance(series, dict):
            continue
        added = False
        for key, field in _XHS_DAILY.items():
            points = series.get(key)
            if not isinstance(points, list):
                continue
            for pt in points:
                if not isinstance(pt, dict):
                    continue
                date = _xhs_datetime(pt.get("date") or pt.get("stat_date") or pt.get("day"))
                value = _opt_num(pt.get("value") if pt.get("value") is not None else pt.get("count"))
                if date is None or value is None:
                    continue
                day = date.date().isoformat()
                row = days.setdefault(day, {"statDate": day, "extraMetrics": {}})
                target = row["extraMetrics"] if field in _XHS_EXTRA else row
                target[field] = value
                added = True
        if added:
            break


async def _load_more_xhs_notes(page, works: Dict[str, Any], total: Optional[int]) -> None:
    """Only scroll the creator's current list. Stop on a complete or stalled page."""
    if total is None or not works or len(works) >= total:
        return
    for _ in range(40):
        before = len(works)
        scrolled = await page.locator("div.content").evaluate_all(
            """nodes => {
                const panel = nodes.find(el => el.clientHeight > 0 && el.scrollHeight > el.clientHeight);
                if (!panel) return false;
                panel.scrollTop = panel.scrollHeight;
                return true;
            }"""
        )
        if not scrolled:
            break
        for _ in range(20):
            await asyncio.sleep(0.25)
            if len(works) > before:
                break
        if len(works) == before or len(works) >= total:
            break


def _xhs_followers(home: Dict[str, Any], observed: set[str]) -> Optional[int]:
    """Use the creator's own profile total, never recommendations or net growth."""
    owner = str(home.get("red_num") or "").strip()
    if not owner or owner not in observed:
        return None
    value = _opt_num(home.get("fans_count"))
    return value if value is not None and value >= 0 else None


def _xhs_apply_analysis(works: Dict[str, Any], reports: Dict[str, Any]) -> int:
    """Attach metrics solely by note ID, preserving the management list's counters."""
    matched = 0
    for wid, data in reports.items():
        if wid not in works:
            continue
        target = works[wid]
        extra = target.setdefault("extraMetrics", {})
        fields = (
            ("exposureCount", _opt_num, ("imp_count", "exposure_count")),
            ("coverCtr", _pct, ("coverClickRate", "cover_click_rate", "click_rate")),
            ("avgPlayTimeSec", _opt_float, ("avg_view_time", "view_time_avg")),
            ("followCount", _opt_num, ("increase_fans_count", "new_fans")),
            ("danmaku", _opt_num, ("danmaku_count",)),
        )
        for dst, parse, aliases in fields:
            raw = next((data[k] for k in aliases if data.get(k) is not None), None)
            parsed = parse(raw)
            if parsed is not None:
                extra[dst] = parsed
        if "exposureCount" in extra:
            target["exposureCount"] = extra["exposureCount"]
        if any(extra.get(field[0]) is not None for field in fields[:4]):
            matched += 1
        for key, name in (("views", "read_count"), ("likes", "like_count"), ("comments", "comment_count"),
                          ("favorites", "fav_count"), ("shares", "share_count")):
            if target.get(key) is None:
                target[key] = _opt_num(data.get(name))
    return matched


async def _xhs_expand_analysis(page, reports: Dict[str, Any], total: list[int]) -> None:
    """Select a supported 180-day publication range in the dashboard; no API replay."""
    start = page.locator(".d-daterangepicker-input-start input")
    end = page.locator(".d-daterangepicker-input-end input")
    if await start.count() != 1 or await end.count() != 1:
        return
    last_day = datetime.strptime(await end.input_value(), "%Y-%m-%d").date()
    first = (last_day - timedelta(days=179)).isoformat()
    if await start.input_value() != first:
        async with page.expect_response(
            lambda r: "/api/galaxy/creator/datacenter/note/analyze/list" in r.url, timeout=9000,
        ):
            await start.fill(first, timeout=3000)
            await start.press("Enter", timeout=3000)
        await asyncio.sleep(0.5)
    # Only use explicit next-page controls inside the active analytics table.
    for _ in range(40):
        if not total or not reports or len(reports) >= total[0]:
            break
        btn = page.get_by_role("button", name="下一页", exact=True)
        if await btn.count() != 1 or not await btn.is_enabled() or not await btn.is_visible():
            break
        before = len(reports)
        async with page.expect_response(
            lambda r: "/api/galaxy/creator/datacenter/note/analyze/list" in r.url, timeout=9000,
        ):
            await btn.click(timeout=3000)
        for _ in range(12):
            await asyncio.sleep(0.25)
            if len(reports) > before:
                break
        if len(reports) <= before:
            break


async def crawl_xiaohongshu_account(account: Dict[str, Any], *, interactions_only: bool = False) -> Dict[str, Any]:
    """通过 Prism 内嵌浏览器上下文加载账号 Cookie，抓取小红书创作者中心笔记与 30 天日报。"""
    from pathlib import Path  # noqa: PLC0415
    from myUtils.cookie_manager import cookie_manager  # noqa: PLC0415
    from utils.automation_provider import async_playwright  # noqa: PLC0415
    from myUtils.automation_context_factory import create_context_with_policy  # noqa: PLC0415

    cookie_file = account.get("cookie_file") or ""
    cookie_path = Path(cookie_manager._resolve_cookie_path(cookie_file))
    if not cookie_path.is_file():
        raise RuntimeError("小红书账号缺少 Cookie 文件，请在内置电脑或账号管理重新登录")

    state = json.loads(cookie_path.read_text(encoding="utf-8"))
    started_at = datetime.now().isoformat(timespec="seconds")
    bound_id = str(account.get("user_id") or "").strip()
    public_account_id = bound_id or str(account.get("account_id") or "").strip()
    account_name = str(account.get("name") or public_account_id).strip()

    works_map: Dict[str, Dict[str, Any]] = {}
    day_map: Dict[str, Dict[str, Any]] = {}
    profiles: list[set[str]] = []
    profile_ready = asyncio.Event()
    notes_ready = asyncio.Event()
    home: Dict[str, Any] = {}
    reports: Dict[str, Any] = {}
    report_total: list[int] = []
    expected_notes: Optional[int] = None

    pw = await async_playwright().start()
    browser = ctx = None
    try:
        browser, ctx, _, _ = await create_context_with_policy(
            pw,
            platform="xiaohongshu",
            account_id=None,
            headless=True,
            storage_state=state,
            force_ephemeral=True,
            disable_proxy=True,
        )
        page = await ctx.new_page()

        def _ingest_note(note: Dict[str, Any], *, published_tab: bool = False) -> None:
            wid = str(note.get("id") or note.get("note_id") or "").strip()
            if not wid:
                return
            published = _xhs_datetime(note.get("post_time") or note.get("time"))
            existing = works_map.get(wid) or {
                "workId": wid,
                "title": "",
                "workUrl": f"https://www.xiaohongshu.com/explore/{wid}",
                "coverUrl": None,
                "publishedAt": None,
                "publishStatus": "已发布",
                "visibility": "公开",
                "views": None,
                "likes": None,
                "comments": None,
                "shares": None,
                "favorites": None,
                "extraMetrics": {},
            }
            if note.get("display_title") or note.get("title"):
                existing["title"] = str(note.get("display_title") or note.get("title") or "").strip()[:300]
            cover = note.get("cover_url") or note.get("cover")
            images = note.get("images_list")
            if not cover and isinstance(images, list) and images:
                cover = images[0]
            if isinstance(cover, dict):
                cover = cover.get("url")
            if isinstance(cover, str) and cover.startswith(("https://", "http://")):
                existing["coverUrl"] = cover
            if published:
                existing["publishedAt"] = published.isoformat(timespec="seconds")
            if interactions_only:
                # The mixed management list also holds unpublished notes.
                # Only confirmed published rows may introduce a new work.
                published_tag = published_tab or note.get("tab_status") in ("已发布", "published")
                now = datetime.now(_XHS_TIMEZONE).replace(tzinfo=None)
                existing["publishStatus"] = "已发布" if published and published_tag and published <= now else None
                existing["visibility"] = None
                for source, metric in (
                    ("like_count", "likes"), ("likes", "likes"),
                    ("comment_count", "comments"), ("comments_count", "comments"),
                ):
                    value = _interaction_count(note.get(source))
                    if value is not None:
                        existing[metric] = value
                works_map[wid] = existing
                return
            for src_k, dst_k in (
                ("read_count", "views"),
                ("view_count", "views"),
                ("views", "views"),
                ("like_count", "likes"),
                ("likes", "likes"),
                ("comment_count", "comments"),
                ("comments_count", "comments"),
                ("collect_count", "favorites"),
                ("fav_count", "favorites"),
                ("collected_count", "favorites"),
                ("share_count", "shares"),
                ("shared_count", "shares"),
            ):
                nv = _opt_num(note.get(src_k))
                if nv is not None:
                    existing[dst_k] = nv
            works_map[wid] = existing

        async def _on_resp(resp):
            nonlocal public_account_id, account_name, expected_notes
            u = resp.url
            if interactions_only:
                source = urlsplit(u)
                if source.scheme != "https" or source.hostname != "creator.xiaohongshu.com" or source.path not in {
                    "/api/galaxy/user/info", "/api/galaxy/v2/creator/note/user/posted",
                }:
                    return
            try:
                if "/api/galaxy/user/info" in u:
                    j = await resp.json()
                    data = j.get("data") if j.get("code") == 0 else None
                    if isinstance(data, dict) and (data.get("redId") or data.get("userId")):
                        profiles.append({str(data[k]).strip() for k in ("redId", "userId") if data.get(k)})
                        public_account_id = bound_id or str(data.get("redId") or data.get("userId"))
                        account_name = str(data.get("userName") or account_name)
                        profile_ready.set()
                elif "/api/galaxy/creator/home/personal_info" in u:
                    j = await resp.json()
                    if j.get("code") == 0 and isinstance(j.get("data"), dict):
                        home.update({k: j["data"].get(k) for k in ("red_num", "fans_count")})
                elif "/api/galaxy/v2/creator/note/user/posted" in u:
                    j = await resp.json()
                    posted = j.get("data") or {}
                    if interactions_only and (j.get("code") != 0 or not isinstance(posted.get("notes"), list)):
                        return
                    published_tab = False
                    for tag in posted.get("tags") or []:
                        if isinstance(tag, dict) and tag.get("checked"):
                            expected_notes = _opt_num(tag.get("notes_count"))
                            published_tab = tag.get("name") in ("已发布", "已发布笔记", "公开笔记")
                    for n in posted.get("notes") or []:
                        if isinstance(n, dict):
                            _ingest_note(n, published_tab=published_tab)
                    notes_ready.set()
                elif "/api/galaxy/creator/datacenter/note/analyze/list" in u:
                    j = await resp.json()
                    d = j.get("data") or {}
                    if j.get("code") != 0:
                        return
                    count = _opt_num(d.get("total"))
                    if count is not None:
                        report_total[:] = [count]
                    for n in d.get("note_infos") or d.get("list") or []:
                        if isinstance(n, dict):
                            key = str(n.get("id") or n.get("note_id") or "").strip()
                            if key:
                                reports[key] = n
                elif "/api/galaxy/v2/creator/datacenter/account/base" in u:
                    j = await resp.json()
                    _merge_xhs_daily(j.get("data") or {}, day_map)
            except Exception:
                logger.warning("[CreatorCrawler] 小红书部分数据解析失败")

        page.on("response", _on_resp)
        note_manager = "https://creator.xiaohongshu.com/new/note-manager"
        targets = (note_manager,) if interactions_only else (
            "https://creator.xiaohongshu.com/new/home",
            note_manager,
            "https://creator.xiaohongshu.com/statistics/data-analysis",
            "https://creator.xiaohongshu.com/statistics/account/v2",
        )
        for target_url in targets:
            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                if not interactions_only:
                    await asyncio.sleep(3.5)
            except Exception:
                if target_url.endswith("/new/home"):
                    logger.warning("[CreatorCrawler] 小红书首页不可用，跳过本次总粉丝更新")
                    continue
                raise
            if "/login" in (page.url or "").lower():
                raise RuntimeError("小红书登录态已失效，请在内置电脑或账号管理重新扫码登录")
            if target_url == note_manager:
                if interactions_only:
                    try:
                        await asyncio.wait_for(asyncio.gather(profile_ready.wait(), notes_ready.wait()), timeout=12)
                    except TimeoutError as exc:
                        raise RuntimeError("小红书创作者中心未返回可核实的账号和作品列表") from exc
                await _load_more_xhs_notes(page, works_map, expected_notes)

            elif target_url.endswith("/data-analysis"):
                try:
                    await _xhs_expand_analysis(page, reports, report_total)
                except Exception:
                    logger.warning("[CreatorCrawler] 小红书分析窗口未完整展开，将保留已取得的指标")

        if not profiles:
            raise RuntimeError("小红书创作者中心未能核实当前账号，已停止本次写入")
        for ids in profiles:
            _check_creator_identity(public_account_id, *ids)
        if interactions_only:
            sampled = [work for work in works_map.values() if work["likes"] is not None or work["comments"] is not None]
            if works_map and not sampled:
                raise RuntimeError("小红书作品列表未返回点赞或评论计数")
            return {"works": sampled}
        followers = _xhs_followers(home, set.intersection(*profiles))
        depth = _xhs_apply_analysis(works_map, reports)
    finally:
        if ctx:
            await ctx.close()
        if browser:
            await browser.close()
        await pw.stop()

    works = list(works_map.values())
    daily = sorted(day_map.values(), key=lambda x: x["statDate"])
    coverage = f"{len(works)}/{expected_notes}" if expected_notes is not None else str(len(works))
    return {
        "runId": f"local_xhs_{secrets.token_hex(6)}",
        "platform": "xiaohongshu",
        "publicAccountId": public_account_id,
        "accountName": account_name,
        "followersTotal": followers,
        "sourcePage": "https://creator.xiaohongshu.com/new/note-manager",
        "windowLabel": f"本地爬虫 · 小红书 {coverage} 篇笔记，{depth} 篇含深度指标，{len(daily)} 天日报",
        "collectorVersion": "local-1.5.0",
        "startedAt": started_at,
        "works": works,
        "daily": daily,
    }


# ===========================================================================
# 5. 微信公众号 / 服务号官方后台爬虫（mp.weixin.qq.com Cookie 直采，无需 TikHub）
# ===========================================================================


async def crawl_wechat_mp_account(account: Dict[str, Any]) -> Dict[str, Any]:
    import re as _re
    from urllib.parse import parse_qs, urlparse

    cookie_data = _read_cookie_for(account)
    cookie_header = _extract_cookie_header(cookie_data, "weixin.qq.com") or _extract_cookie_header(cookie_data)
    if not cookie_header:
        raise RuntimeError("公众号/服务号缺少有效 Cookie，请在「账号管理」重新扫码登录")

    started_at = datetime.now().isoformat(timespec="seconds")
    headers = {
        "Cookie": cookie_header,
        "Referer": "https://mp.weixin.qq.com/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    }

    async with httpx.AsyncClient(headers=headers, timeout=25.0, follow_redirects=True) as client:
        home_resp = await client.get("https://mp.weixin.qq.com/")
        home_url = str(home_resp.url)
        home_html = home_resp.text or ""

        token = ""
        parsed_q = parse_qs(urlparse(home_url).query)
        if parsed_q.get("token"):
            token = str(parsed_q["token"][0]).strip()
        if not token:
            m_tok = _re.search(r"""token["']?\s*[:=]\s*["']?(\d{5,20})["']?""", home_html)
            if m_tok:
                token = m_tok.group(1)
        if not token:
            raise RuntimeError("公众号/服务号登录态已失效，请在「账号管理」重新扫码登录")

        public_id = str(account.get("user_id") or account.get("account_id") or account.get("id") or "")
        m_gh = _re.search(r"""\b(gh_[A-Za-z0-9_]{6,80})\b""", home_html)
        if m_gh and not public_id.startswith("gh_"):
            public_id = m_gh.group(1)

        account_name = str(account.get("name") or public_id)
        m_nick = _re.search(r"""nick_name["']?\s*[:=]\s*["']([^"']{1,80})["']""", home_html)
        if m_nick and (not account_name or account_name == public_id):
            account_name = m_nick.group(1).strip()

        followers_total: Optional[int] = None
        m_fans = _re.search(r"""(?:total_user|fans_num|user_count)["']?\s*[:=]\s*(\d+)""", home_html)
        if m_fans:
            followers_total = _opt_num(m_fans.group(1))

        # 1) 优先拉取最近 90 天图文统计明细（阅读/点赞/在看/分享/收藏/评论）
        end_dt = datetime.now().date()
        begin_dt = end_dt - timedelta(days=90)
        stats_by_msgid: Dict[str, Dict[str, Any]] = {}
        stats_by_title: Dict[str, Dict[str, Any]] = {}
        daily: List[Dict[str, Any]] = []

        try:
            r_all = await client.get(
                "https://mp.weixin.qq.com/misc/appmsganalysis",
                params={
                    "action": "all",
                    "begin_date": begin_dt.strftime("%Y-%m-%d"),
                    "end_date": end_dt.strftime("%Y-%m-%d"),
                    "order_by": "1",
                    "order_direction": "2",
                    "token": token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": "1",
                },
            )
            j_all = r_all.json() if r_all.status_code == 200 else {}
            raw_stats = (
                (j_all.get("total_article_data") or {}).get("list")
                or j_all.get("list")
                or []
            )
            for row in raw_stats if isinstance(raw_stats, list) else []:
                if not isinstance(row, dict):
                    continue
                msgid = str(row.get("msgid") or "").strip()
                title_k = str(row.get("title") or "").strip()
                if msgid:
                    stats_by_msgid[msgid] = row
                if title_k:
                    stats_by_title[title_k] = row
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[CreatorCrawler] wechat appmsganalysis all skipped: {exc}")

        try:
            r_daily = await client.get(
                "https://mp.weixin.qq.com/misc/appmsganalysis",
                params={
                    "action": "report",
                    "type": "daily_v2",
                    "begin_date": (end_dt - timedelta(days=30)).strftime("%Y-%m-%d"),
                    "end_date": end_dt.strftime("%Y-%m-%d"),
                    "token": token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": "1",
                },
            )
            j_daily = r_daily.json() if r_daily.status_code == 200 else {}
            raw_daily = j_daily.get("list") or (j_daily.get("data") or {}).get("list") or []
            for row in raw_daily if isinstance(raw_daily, list) else []:
                if not isinstance(row, dict):
                    continue
                stat_date = str(row.get("ref_date") or row.get("date") or "").strip()
                if not stat_date:
                    continue
                daily.append(
                    {
                        "statDate": stat_date,
                        "views": _opt_num(row.get("int_page_read_count") or row.get("read_count")),
                        "likes": _opt_num(row.get("like_num") or row.get("old_like_num")),
                        "shares": _opt_num(row.get("share_count")),
                        "favorites": _opt_num(row.get("add_to_fav_count")),
                        "followersTotal": followers_total,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[CreatorCrawler] wechat appmsganalysis daily skipped: {exc}")

        # 2) 拉取已发布图文列表（appmsgpublish）
        works: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        cutoff_ts = _six_months_ago_ts()

        for page_idx in range(6):
            r_pub = await client.get(
                "https://mp.weixin.qq.com/cgi-bin/appmsgpublish",
                params={
                    "sub": "list",
                    "search_field": "null",
                    "begin": str(page_idx * 10),
                    "count": "10",
                    "query": "",
                    "fakeid": "",
                    "type": "101_1",
                    "free_publish_type": "1",
                    "sub_action": "list_ex",
                    "token": token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": "1",
                },
            )
            if r_pub.status_code != 200:
                break
            j_pub = r_pub.json()
            base_resp = j_pub.get("base_resp") or {}
            ret = base_resp.get("ret")
            if ret not in (None, 0):
                if page_idx == 0:
                    raise RuntimeError(f"公众号后台接口返回错误（ret={ret}），请确认登录态有效")
                break

            pub_page_raw = j_pub.get("publish_page")
            pub_page = json.loads(pub_page_raw) if isinstance(pub_page_raw, str) and pub_page_raw else (pub_page_raw or {})
            pub_list = pub_page.get("publish_list") or []
            if not pub_list:
                break

            reached_cutoff = False
            for entry in pub_list:
                if not isinstance(entry, dict):
                    continue
                pub_info_raw = entry.get("publish_info")
                try:
                    pub_info = json.loads(pub_info_raw) if isinstance(pub_info_raw, str) else (pub_info_raw or {})
                except Exception:
                    continue
                sent_info = pub_info.get("sent_info") or {}
                sent_time = _opt_num(sent_info.get("time"))
                appmsgs = pub_info.get("appmsgex") or pub_info.get("appmsg_info") or []
                for msg in appmsgs if isinstance(appmsgs, list) else []:
                    if not isinstance(msg, dict):
                        continue
                    ts = _opt_num(msg.get("update_time") or msg.get("create_time") or sent_time)
                    if ts and ts < cutoff_ts:
                        reached_cutoff = True
                    aid = str(msg.get("aid") or "").strip()
                    appmsgid = str(msg.get("appmsgid") or "").strip()
                    itemidx = str(msg.get("itemidx") or "1").strip()
                    work_id = aid or (f"{appmsgid}_{itemidx}" if appmsgid else "")
                    link = str(msg.get("link") or msg.get("content_url") or "").strip()
                    title = str(msg.get("title") or "").strip()[:300]
                    if not work_id:
                        work_id = link or title
                    if not work_id or work_id in seen_ids:
                        continue
                    seen_ids.add(work_id)

                    matched_stat = (
                        stats_by_msgid.get(f"{appmsgid}_{itemidx}")
                        or stats_by_msgid.get(aid)
                        or stats_by_title.get(title)
                        or {}
                    )
                    views = _opt_num(
                        matched_stat.get("int_page_read_count")
                        or matched_stat.get("read_num")
                        or msg.get("read_num")
                    )
                    likes = _opt_num(
                        matched_stat.get("like_num")
                        or msg.get("like_num")
                        or matched_stat.get("old_like_num")
                        or msg.get("old_like_num")
                    )
                    comments = _opt_num(matched_stat.get("comment_count") or msg.get("comment_num"))
                    shares = _opt_num(matched_stat.get("share_count") or msg.get("share_num"))
                    favorites = _opt_num(matched_stat.get("add_to_fav_count") or msg.get("collect_num"))

                    published_at = (
                        datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                        if ts and ts > 0
                        else str(matched_stat.get("ref_date") or "")
                    )
                    extra: Dict[str, Any] = {"source": "mp.weixin.qq.com"}
                    wow_count = _opt_num(matched_stat.get("old_like_num") or msg.get("old_like_num"))
                    if wow_count is not None:
                        extra["wowCount"] = wow_count

                    works.append(
                        {
                            "workId": work_id,
                            "title": title or "(无标题文章)",
                            "workUrl": link or None,
                            "coverUrl": str(msg.get("cover") or msg.get("cover_img") or "").strip() or None,
                            "duration": None,
                            "publishedAt": published_at or None,
                            "publishStatus": "已发布",
                            "visibility": "公开",
                            "views": views,
                            "likes": likes,
                            "comments": comments,
                            "shares": shares,
                            "favorites": favorites,
                            "extraMetrics": extra,
                        }
                    )

            if reached_cutoff or len(pub_list) < 10:
                break

        # 3) 如果 appmsgpublish 没返回但 appmsganalysis 有文章统计，兜底写入统计表里的文章
        if not works and stats_by_msgid:
            for msgid, row in stats_by_msgid.items():
                works.append(
                    {
                        "workId": msgid,
                        "title": str(row.get("title") or "(无标题文章)").strip()[:300],
                        "workUrl": None,
                        "coverUrl": None,
                        "duration": None,
                        "publishedAt": str(row.get("ref_date") or "") or None,
                        "publishStatus": "已发布",
                        "visibility": "公开",
                        "views": _opt_num(row.get("int_page_read_count")),
                        "likes": _opt_num(row.get("like_num") or row.get("old_like_num")),
                        "comments": _opt_num(row.get("comment_count")),
                        "shares": _opt_num(row.get("share_count")),
                        "favorites": _opt_num(row.get("add_to_fav_count")),
                        "extraMetrics": {"source": "mp.weixin.qq.com"},
                    }
                )

    try:
        from myUtils import wechat_mp_store  # noqa: PLC0415

        wechat_mp_store.upsert_source(
            username=public_id,
            nickname=account_name,
            article_count=len(works),
            description="微信公众号官方后台直采",
        )
    except Exception:
        pass

    return {
        "runId": f"local_wx_{secrets.token_hex(6)}",
        "platform": "wechat",
        "publicAccountId": public_id,
        "accountName": account_name,
        "sourcePage": "https://mp.weixin.qq.com/",
        "followersTotal": followers_total,
        "windowLabel": f"本地爬虫 · 公众号官方后台{len(works)}篇文章",
        "collectorVersion": "local-1.3.0",
        "startedAt": started_at,
        "works": works,
        "daily": daily,
    }


# ===========================================================================
# 统一调度与异步任务登记
# ===========================================================================

_CRAWLERS = {
    "bilibili": crawl_bilibili_account,
    "douyin": crawl_douyin_account,
    "channels": crawl_channels_account,
    "xiaohongshu": crawl_xiaohongshu_account,
    "wechat": crawl_wechat_mp_account,
    "wechat_mp": crawl_wechat_mp_account,
}

_crawler_jobs: Dict[str, Dict[str, Any]] = {}
_creator_collection_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()


def creator_collection_lock(platform: str, public_account_id: str) -> asyncio.Lock:
    """Serialize creator-center collection for a single account on this process."""
    key = (platform, public_account_id)
    lock = _creator_collection_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _creator_collection_locks[key] = lock
    return lock


async def collect_work_interactions(platform: str, account: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read only the cumulative likes and comments from a bound creator's work list."""
    if not str(account.get("user_id") or "").strip():
        raise RuntimeError("绑定账号缺少可核实的用户标识，请重新登录")
    if platform == "douyin":
        result = await crawl_douyin_account(account, interactions_only=True)
    elif platform == "xiaohongshu":
        result = await crawl_xiaohongshu_account(account, interactions_only=True)
    else:
        raise ValueError("作品互动采集当前支持抖音和小红书")
    return result["works"]


async def run_local_creator_crawl(
    *,
    platform: str,
    account_ids: Optional[List[str]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    platform_key = (platform or "").strip().lower()
    if platform_key not in _CRAWLERS:
        raise ValueError(f"本地创作者爬虫支持平台：{', '.join(_CRAWLERS.keys())}")

    accounts = _list_platform_accounts(platform_key, account_ids)
    if not accounts:
        return {
            "platform": platform_key,
            "total_accounts": 0,
            "success_accounts": 0,
            "failed_accounts": 0,
            "results": [],
            "errors": [{"error": f"当前工作区未绑定 {platform_key} 账号，请先在账号管理登录或使用内置电脑 Chrome 扩展采集"}],
        }

    store = OfficialMediaStore(db_path=db_path or settings.DATABASE_PATH)
    crawl_fn = _CRAWLERS[platform_key]
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    for acc in accounts:
        acc_id = str(acc.get("account_id") or acc.get("id") or "")
        acc_name = str(acc.get("name") or acc_id)
        owner = str(acc.get("user_id") or acc_id).strip()
        try:
            async with creator_collection_lock(platform_key, owner):
                payload = await crawl_fn(acc)
                receipt = store.ingest(payload, sync_to_analytics=True, source_type="local_crawler")
            results.append({"account_id": acc_id, "account_name": acc_name, "ok": True, "receipt": receipt})
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[CreatorCrawler] {platform_key}/{acc_name} failed: {exc}")
            errors.append({"account_id": acc_id, "account_name": acc_name, "error": str(exc)})

    return {
        "platform": platform_key,
        "total_accounts": len(accounts),
        "success_accounts": len(results),
        "failed_accounts": len(errors),
        "results": results,
        "errors": errors,
    }


def start_crawler_job(platform: str, account_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    platform_key = (platform or "").strip().lower()
    if platform_key not in _CRAWLERS:
        raise ValueError(f"本地创作者爬虫支持平台：{', '.join(_CRAWLERS.keys())}")
    job_id = f"crawl_{platform_key}_{secrets.token_hex(5)}"
    job = {
        "job_id": job_id,
        "platform": platform_key,
        "status": "running",
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "finished_at": None,
        "result": None,
    }
    _crawler_jobs[job_id] = job
    db_path = str(settings.DATABASE_PATH)

    async def _runner() -> None:
        try:
            res = await run_local_creator_crawl(platform=platform_key, account_ids=account_ids, db_path=db_path)
            job["result"] = res
            if res["success_accounts"] > 0 and res["failed_accounts"] == 0:
                job["status"] = "done"
            elif res["success_accounts"] > 0:
                job["status"] = "partial"
            else:
                job["status"] = "failed"
        except Exception as exc:  # noqa: BLE001
            job["status"] = "failed"
            job["result"] = {"error": str(exc)}
        finally:
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")

    asyncio.create_task(_runner())
    return job


def get_crawler_job(job_id: str) -> Optional[Dict[str, Any]]:
    return _crawler_jobs.get(job_id)
